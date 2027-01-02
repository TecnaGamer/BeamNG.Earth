-- Roads near the player (docs/ROADMAP.md v1.6 "Roads", server/roads.py): the server announces road
-- tiles (`roads_tile`: a JSON file of chunks in the anchor frame) and drops them (`roads_drop`); each
-- chunk becomes one DecalRoad drawn on the physics ground (engine probes P1-P3, 2026-10-11: they
-- render on the hidden block, re-clip by themselves when it is re-imported or moved, and cost
-- ~0.45 ms per 100-node road with insertNodeNoRegen + regenerate). Creation and deletion run under the
-- frame governor (kinds roadChunk / roadDelete). A new anchor makes every road of the old one go
-- (the server sends the new frame's tiles again).
--
-- Materials are stock ones from official levels, loaded at runtime from the player's own install
-- (nothing copied): West Coast USA's asphalt strip, sidewalks and lines, Johnson Valley's dirt road
-- tracks, Italy's cobblestone.
--
-- Raised sidewalks (curbs, sidewalk slabs): one mesh per tile (server/sidewalks.py, the way West
-- Coast USA builds its sidewalks: one modelled mesh per district, with its `curbs` and `sidewalk1`
-- materials), announced as the tile's "walk" {shape, pos} and shown as a TSStatic that collides with
-- its visible mesh. A TSStatic only collides after be:reloadCollision() (asynchronous: in effect a
-- frame later; ~1.8 ms), so that runs once per RELOAD_EVERY_S at most while sidewalks come and go.
-- (First cut, replaced: a MeshRoad per sidewalk piece, 3 draw calls each and no curb profile.)
-- Storm drains are DecalRoad chunks like the rest (Driver Training's m_metal_grid_drain).
-- Console: beamngEarth_roads.status(), .setEnabled(bool)

local stopwatch = require('beamngEarth/stopwatch')
local sea = require('beamngEarth/sea')
local clifftalus = require('beamngEarth/clifftalus')
local speedtraps = require('beamngEarth/speedtraps')
local railparts = require('beamngEarth/railparts')      -- the railway pieces solid only some of the time

local M = {}
M.railplace = require('beamngEarth/railplace')          -- a train set on the rails (a key)

-- Bounded streamed parts, matching server/cliffscene.py. Faces are content;
-- contact strips follow the anchor's terrain skin through swaps and rebases.
M.CLIFF_WHATS, M.CLIFF_STRIPS = {}, {}
for i = 1, 64 do M.CLIFF_WHATS[i] = i == 1 and 'cliff' or ('cliff'..i) end
for i = 1, 24 do M.CLIFF_STRIPS[i] = 'cliffStrip'..i end
M.CLIFF_COLLIDERS = {}
for i = 1, 256 do M.CLIFF_COLLIDERS[i] = 'cliffCol'..i end
function M.isCliffCollider(what) return type(what) == 'string' and what:match('^cliffCol%d+$') ~= nil end
function M.isCliff(what) return what == 'cliff' or (type(what) == 'string' and what:match('^cliff%d+$') ~= nil) end
function M.isCliffStrip(what) return type(what) == 'string' and what:match('^cliffStrip%d+$') ~= nil end
-- PR #1412's cliffs (server BNE_CLIFFS): their parts join the tile loops only after hello says cliffs are on
-- (M.configureCliffs); off, every list and loop is the one without them (no entries, no per-part matching).
M._cliffsOn, M._projected = false, false
M.DECK_PIECES, M.DECK_PIECE_SET = {}, {}
for i = 1, 48 do
  local what = 'deckCol'..i
  M.DECK_PIECES[i], M.DECK_PIECE_SET[what] = what, true
end
local function withDeckPieces(list)
  for _, what in ipairs(M.DECK_PIECES) do list[#list+1] = what end
  return railparts.with(list)
end
-- PR #1129's mapped boundaries (server BNE_MAPPED_BOUNDARIES): the same, only after hello says they are on
-- (M.configureBoundaries). Hedges are drawn only: nothing collides with them.
M.BOUNDARY_WHATS = { 'boundary', 'boundary2', 'boundary3', 'boundary4', 'hedge', 'hedge2', 'hedge3', 'hedge4',
  'hedgeStock', 'hedgeStock2', 'hedgeStock3', 'hedgeStock4' }
M._boundariesOn = false
function M.isHedge(what) return type(what) == 'string' and what:sub(1, 5) == 'hedge' end
local function withStreamParts(list)
  withDeckPieces(list)
  if M._boundariesOn then for _, what in ipairs(M.BOUNDARY_WHATS) do list[#list+1] = what end end
  if not M._cliffsOn then return list end
  if M._projected then list[#list+1] = 'cliff'; return list end
  for _, what in ipairs(M.CLIFF_WHATS) do list[#list+1] = what end
  for _, what in ipairs(M.CLIFF_STRIPS) do list[#list+1] = what end
  for _, what in ipairs(M.CLIFF_COLLIDERS) do list[#list+1] = what end
  return list
end


M.MATERIAL_FILES = { '/levels/west_coast_usa/art/road/main.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/fr_traffic/main.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/de_autobahn/de_autobahn.materials.json',   -- the German Autobahn signs (deautobahn)
  '/levels/east_coast_usa/art/road/main.materials.json',         -- ECA_road_edge_dirt (the asphalt's edge, roads.EDGE_DECAL)
  '/levels/west_coast_usa/art/decals/main.materials.json',       -- roadmarkings1 (turn arrows, markings.ARROW_MATERIAL)
  '/levels/west_coast_usa/art/shapes/roads/main.materials.json',   -- curbs, sidewalk1 (the sidewalk mesh)
  '/levels/johnson_valley/art/decalroad/main.materials.json',
  '/levels/italy/art/shapes/buildings/main.materials.json',        -- italy_cobblestone (paving stones)
  '/levels/driver_training/art/road/main.materials.json',          -- m_metal_grid_drain (storm drains)
  '/levels/gridmap_v2/art/shapes/grid/main.materials.json',        -- m_gm_concrete_plain (concrete streets)
  '/levels/beamng_earth/art/shapes/beamngEarth/regional_signs/main.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/eu_surfaces/main.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/buildings.materials.json',  -- buildings (server/buildings.py)
  '/levels/beamng_earth/art/shapes/beamngEarth/fr_houses/main.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/es_houses/main.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/dirtroad.materials.json',   -- dirt / gravel strips (roads.DIRT_LOOK)
  '/levels/beamng_earth/art/shapes/beamngEarth/roadwear.materials.json',   -- road wear and spots (server roadwear.py)
  '/levels/beamng_earth/art/shapes/beamngEarth/puddles.materials.json',    -- puddles (server roadwear.puddle_chunks, wetlook.lua)
  -- highway signs (server/signstream.py: exit and overhead panels, mile markers, merge warnings)
  '/levels/beamng_earth/art/shapes/beamngEarth/roadside/exit.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/roadside/merge.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/roadside/median.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/barriers.materials.json' }
M.FADE = '450 150'          -- distanceFade: start, range (m)
M.enabled = true
-- the highway signs (server signstream.py, from cody196's PR #363) and the speed-limit signs (speedsigns.py): sign tiles
-- (key "s<tx>_<ty>") carry the render-only shapes SIGN_WHATS; switched off, their objects go but each tile keeps its data
-- (signData) to show again at once
M.signsEnabled = true
M.SIGN_WHATS = { 'exits', 'mileposts', 'merges', 'speeds', 'dirs', 'rsigns', 'autobahn' }
local streamedSignParts = {}
for _, what in ipairs(M.SIGN_WHATS) do streamedSignParts[what] = true end
-- be:reloadCollision() at most this often: every rebuild is a ~20 ms physics frame (2026-10-13, the
-- engine's frame metrics), and while driving new sidewalk tiles arrive all the time. They arrive ~640 m
-- ahead (11 s at 58 m/s), so a few seconds before they collide do not matter. A terrain commit rebuilds
-- collision anyway: M.collisionRebuilt() clears the pending rebuild.
-- 2026-10-14: a rebuild had grown to ~56 ms (1.1 M collision vertices with the buildings) and ran every 3 s
-- while driving, most of the hitches of a 34 mph drive: new colliders now wait up to 6 s (still 11 s of margin
-- at 130 mph), and colliders deleted far behind the car (their stale collision harms nobody) up to 30 s.
M.RELOAD_EVERY_S = 6
-- Collision only near the car (2026-10-15: the rebuild cost scales with every colliding triangle loaded, ~40 ms in
-- Fells Point with all 36 tiles' buildings and sidewalks): a tile's colliders (sidewalks, decks, the buildings'
-- lean collision mesh "bldcol") are made once its centre is within COLLIDE_LEAD_S of driving (COLLIDE_M min / max)
-- and dropped again UNCOLLIDE_M beyond that. The drawn building meshes only render when the tile has a bldcol.
M.TILE_M = 256
M.COLLIDE_M = { 320, 2000 }
M.COLLIDE_LEAD_S = 14
M.UNCOLLIDE_M = 350
M.COLLIDE_CHECK_S = 0.25
M.RELOAD_DELETES_S = 30
M.DELETE_NEAR_M = 200       -- a collider deleted this close to the player counts as new (no ghost walls)
-- High speed (the user, 2026-10-19: "I always want the ground and any bridges/buildings to have collision ... going at
-- high speeds"; at 180 mph a bridge's collider was solid only 32 m ahead, held back by RELOAD_EVERY_S): above
-- FAST_MS the COLLIDE_LEAD_S reach is ahead of the car only (COLLIDE_M max), beside and behind it COLLIDE_M min;
-- and a collider the car reaches within URGENT_S is made solid at once (URGENT_GAP_S between those rebuilds at most).
M.FAST_MS = 25
M.SIDE_PENALTY = 4          -- nextWalk at FAST_MS: m along the path a metre sideways counts as (server roads.py)
M.LEAD_MAX_M = 2000         -- ... and what every tile behind the car comes after
M.URGENT_S = 6
M.URGENT_GAP_S = 1
-- Rebuild by deadline (NEED, 2026-11-13; game perf report: a 45 mph Steam Deck drive in Baltimore ran 70 rebuilds in
-- 4.8 min, each a ~51 ms frame: the physics threads held ~8-17 ms and the physics finishing late by as much again;
-- they outweighed the block swaps). The old rule rebuilt as soon as any collider made since the last rebuild had its
-- tile's centre within URGENT_S of driving + the tile's half-diagonal: colliders made late (the import queue behind
-- ~20 ms imports on a Deck, tiles arriving within reach) each forced a rebuild a second after the last one. Now a
-- collider is due by the distance from the car to what it really covers (its pieces' boxes: sidewalks, decks; else
-- the object's world box; else its tile's square), and the rebuild waits until the nearest pending one is within
-- NEED_S of driving (NEED_MIN_M at least, NEED_PAD_M on top; URGENT_S at FAST_MS and over, as before), so the colliders
-- of several tiles go solid in one rebuild. Every rebuild is global, so the car still meets nothing it could reach
-- before the next one unsolid: the nearest pending collider decides.
M.NEED = true
M.NEED_S = 3
M.NEED_MIN_M = 60
M.NEED_PAD_M = 20
-- ... and one inside that reach still waits up to NEED_GAP_S after the last rebuild while it is beyond the hard reach
-- (NEED_HARD_S of driving, NEED_HARD_MIN_M at least, + NEED_PAD_M): a tile's building and sidewalk colliders, made a
-- frame or more apart behind a Deck's import queue, went solid in two rebuilds a second apart (URGENT_GAP_S)
M.NEED_GAP_S = 2.5
M.NEED_HARD_S = 1.5
M.NEED_HARD_MIN_M = 30
-- What the car drives on comes first (nextWalk): a bridge deck's or a tunnel's collider counts this much nearer than the
-- rest (on a Steam Deck at 80 mph in Phoenix the import queue grew to 140 behind ~20 ms imports, and an I-10 overpass's
-- deck turned solid only as the car reached it, behind the sidewalks' and buildings' colliders of the same tiles)
M.DRIVE_FIRST_M = 400
-- A walk whose nextWalk key (m: distance, or along the path ahead when fast) is within this is a 'near' unit of the
-- governor's lanes (always first); the rest of a place's meshes share with the far tiles while those wait (2026-11-13:
-- a cached Fells Point's far field waited ~10 s behind every building and sidewalk of the place)
M.NEAR_FIRST_M = 400
-- ... and one the car reaches within URGENT_S (150 m at least) is made at once, whatever the governor's budget (its cost
-- still charged: what follows waits), one every URGENT_EVERY_FRAMES at most: at ~20 ms an import on a Steam Deck, the
-- 2-4 ms budget let ~3 a second through, fewer than a city's tiles bring at 80 mph
M.URGENT_EVERY_FRAMES = 3
-- The road import queue on a Steam Deck (2026-11-14, 45 mph drives in Fells Point and Des Moines: the road surface
-- missing under the car in 23 % of checks with its tile's data in, parts drawn a median 4.3 s (p90 13.8 s) after their
-- data, the queue at 37-106; ~1.2 meshes a second made, waiting on the governor's bucket in 98 % of the frames they
-- waited, while the whole drive's road meshes cost ~3 s of Lua):
--  * KIND_SPLIT: each class of mesh its own governor kind (walkKind: estimate and engine share): one 'roadWalk' estimate
--    for all, dragged to 8-17 ms by the drawn buildings and the far geotiles' 30-100 ms parts, held a 5 ms sidewalk
--    collider back as if it cost that much;
--  * DUE: what the car reaches within DUE_S (DUE_MIN_M at least) is due: the governor's target goes up for it and a due
--    mesh that waits for tokens reserves them against the far tiles' units (governor.lua setDue / reserve);
--  * ORDER_MS: from this speed up nextWalk ranks by the way ahead (behind the car last), not only when fast (FAST_MS:
--    at 45 mph the tiles behind ranked with those ahead);
--  * RENDER_AFTER_M: a render-only mesh (drawn buildings, rails, wires) ranks like a collider this much farther, no
--    longer after every collider of the place (a building beside the car waited for a collider 500 m off); nil: after
--    them all, as before;
--  * URGENT_SURFACES: the drawn road and sidewalks of the tile the car is in, and of those it reaches within
--    URGENT_SURFACE_S (URGENT_SURFACE_MIN_M at least), are made at once like an urgent deck (urgentWalk).
M.KIND_SPLIT = true
M.WALK_KIND = { road = 'roadSurf', walk = 'roadSurf', bank = 'roadSurf', walkcol = 'roadCol', bldcol = 'roadCol', railcol = 'roadCol',
  railcol2 = 'roadCol', railcol3 = 'roadCol', buscol = 'roadCol', barrier = 'roadCol', deck = 'roadDrive',
  tunnel = 'roadDrive' }
for _, what in ipairs(M.DECK_PIECES) do M.WALK_KIND[what] = 'roadDrive' end
M.WALK_KIND.modelRamp, M.WALK_KIND.modelRampCol = 'roadSurf', 'roadDrive'
M.DUE = true
M.DUE_S = 10
M.DUE_MIN_M = 150
M.ORDER_MS = 5
M.RENDER_AFTER_M = 200
M.URGENT_SURFACES = true
M.URGENT_SURFACE_S = 4
M.URGENT_SURFACE_MIN_M = 40
-- ... and above this many queued meshes the walk loop sorts the queue once a frame by nextWalk's key instead of
-- scanning it per pop (nextWalk is O(n) a call; a post-teleport queue holds thousands of entries, and at the
-- governor's few meshes a frame the scans were O(n) each, every frame until it drained)
M.WALK_SORT_MIN = 16
-- ... once this many meshes were admitted in the frame (the selection is built when the next one is: a heapify of
-- the keys that pick's scan recorded). 1, measured (tq507 micro-benchmark, 100 / 2,000 / 25,000 queued): a frame of
-- 2 imports pays 0.82-0.96 of dev's queue work, 3 or more 0.17-0.73, 1 import +1-5% (the recording scan);
-- with 2 the 2- and 3-import frames paid about dev's
M.WALK_SORT_AFTER = 1
-- The governor kind of a walkQ mesh (KIND_SPLIT above), and the far geotiles' parts'.
function M.walkKind(what)
  if not M.KIND_SPLIT then return 'roadWalk' end
  return M.WALK_KIND[what] or 'roadWalk'
end
local function farKind() return M.KIND_SPLIT and 'roadFar' or 'roadWalk' end
-- The distance (m) within which a queued mesh is due at speed v (m/s).
function M.dueReach(v)
  return math.max(M.DUE_MIN_M, (v or 0) * M.DUE_S)
end
-- No be:reloadCollision for SWAP_QUIET_FRAMES frames and SWAP_QUIET_MS after a terrain .ter swap (M.terrainSwapped): the
-- swapped block's collision follows by itself a frame later, and a rebuild in between took the block before its
-- heights were in: flat ground at z 0 for a second, and a ball at 180 mph sank under the real ground and fell through
-- it for good (in-game 2026-10-19, once the urgent rebuilds above made that coincidence common).
M.SWAP_QUIET_FRAMES = 3
M.SWAP_QUIET_MS = 150
-- A collision rebuild (be:reloadCollision, ~10-25 ms on a Steam Deck) in a frame that already spent RELOAD_ROOM_MS on
-- imports waits for the next frame, RELOAD_WAIT_FRAMES at most, unless the car is held over a collider (holdActive):
-- an urgent import, another and the rebuild made 70-80 ms frames on a Deck's Baltimore drive (2026-10-23)
-- No non-urgent be:reloadCollision while the player's car rolls between ROLL_MIN_MS and FAST_MS, for ROLL_DEFER_S at
-- most: a rebuild while a car's wheels roll on the terrain block traps them in it (in game 2026-11-10, Roamer and stock
-- pickup alike, 49.92283,-116.98674 and 36.98141,-110.11461: within 0.1 s of each rebuild the rear wheels' contact force
-- jumped from ~7 kN to 30-180 kN and the car stopped dead at 3-5 m/s, wheels sunk 0.28 m, stuck for good; at 14 m/s a
-- 94 kN hit it drove out of; parked, rebuilds did nothing). Off-road the trees' 6 s rebuilds hit almost every
-- pull-away. Urgent rebuilds (a collider reached within URGENT_S, the hold) still run at once.
M.ROLL_MIN_MS = 0.1
M.ROLL_DEFER_S = 30
-- No colliders behind a moving car (BEHIND, 2026-11-14; Steam Deck 45 mph Fells Point drive, a census at each of 29
-- rebuilds: 85 % of the tiles' colliders (28 of 33 sidewalk, 33 of 38 building meshes) and ~65 % of the solid trees
-- and props were of tiles behind the car, kept until ~670 m behind by the all-round COLLIDE_M + UNCOLLIDE_M rule. A
-- rebuild's cost on the Deck follows that geometry, not the object count: its Lua (the engine gathering the colliders)
-- ~3 ms + ~4.4 ms per MB of unique collision mesh, the physics thread's tree build ~2 ms + ~0.19 ms per 1,000
-- triangles, over the drive's 89 rebuilds; the colliding instances themselves ~0.2 ms per 1,000).
-- With the car moving at BEHIND_MIN_MS or more (its heading then kept BEHIND_SLOW_S after it slows: red lights, a stop; dropped
-- at once when it moves back along it at 1 m/s or more, jumps, or a drop hold starts), a tile whose near edge (along
-- the heading) is BEHIND_M or more behind the car gets no colliders, and one made already goes once that is
-- BEHIND_M + BEHIND_HYST_M (its deletion far: no prompt rebuild for it, its stale collision behind the car harms nobody).
-- trees.lua takes the same heading for its solid trees and props (trees.BEHIND_M). Other cars' collision foci keep theirs.
M.BEHIND = true
M.BEHIND_MIN_MS = 8
M.BEHIND_M = 100
M.BEHIND_HYST_M = 60
M.BEHIND_SLOW_S = 120
M.BEHIND_JUMP_M = 40       -- the car this much farther in one COLLIDE_CHECK_S than its speed takes it: a jump
-- ... and, with that heading, the colliders ahead (within 45 degrees of it) made AHEAD_LEAD_S of driving out
-- (AHEAD_MAX_M at most; never less than COLLIDE_M / COLLIDE_LEAD_S give): every rebuild makes what is made solid, so
-- the next one is due when a collider made after it comes within needReach, about (made reach - needReach) / speed
-- later (13 s at 45 mph with COLLIDE_M's 320 m: 26 of a drive's 29 rebuilds). 0: off.
M.AHEAD_LEAD_S = 0
M.AHEAD_MAX_M = 600
M.RELOAD_ROOM_MS = 8.0
M.RELOAD_WAIT_FRAMES = 3
local reloadWaits = 0

local newColliders = {}    -- { id, walkQ entry } of the colliders made since the last reloadCollision
local extBoxes = {}        -- boxes { x0, y0, z0, x1, y1, z1 } round other modules' colliders made since the last rebuild
                           -- (M.requestCollision)
local lateCells = {}       -- ... and points due only within hardReach (M.requestLate: trees made solid far ahead), by
local lateN = 0            -- LATE_CELL_M cell ("gx_gy" -> { x0, y0 }); lateN: how many cells
local farDeletes = {}      -- ids of colliders dropped far from the car or behind it (updateCollideRange): their deletion
                           -- waits for any later rebuild (deletesDirty), never a prompt one
local CUSTOM_MATERIALS_PATH = '/levels/beamng_earth/art/shapes/beamngEarth/three_dmr.materials.json'
local customMaterialsNeverLoaded = {}   -- sentinel: matches no readFile() result, so the very first spawnCustom always loads
local customMaterialsContent = customMaterialsNeverLoaded   -- three_dmr.materials.json (3dmr custom meshes): its
    -- own text as of the last load, re-loaded whenever it changes - the server keeps appending materials for
    -- models baked later in the same session (another location, same game run), which a load-once flag missed

local parked = {}          -- walkQ entries of colliders whose tile is not near enough yet
local sinceCollideCheck = stopwatch.new()
local held = {}            -- walkQ entries of colliding meshes held while the player is in their boxes
local noteNewColliders, playerIn, releaseHeld, objectBox, logReload, extGap
local playerNow
local tiles = {}            -- key "a:tx_ty" -> { anchor, objs = { DecalRoad ids }, queued = n, walk = TSStatic id,
                            --   road = TSStatic id }
local walkQ = {}            -- { key, walk = {shape, pos}, what = 'walk' | 'road' } FIFO
-- the walk loop's once-a-frame selection over walkQ (M.update): a binary min-heap (selHeap) of the queue
-- positions at the build, ordered by nextWalk's full-precision key (selKey, after the render/drive adjustments: the
-- lane test), exact ties by queue position - so it pops exactly what repeated nextWalk pops. selQ holds the entry
-- at each built position; selDueF whether it counted toward dueN (within the due reach, not behind: the DUE test).
-- A pop removes with table.remove, so the survivors keep their queue order (a tail swap would change later frames'
-- tie order); an entry's walkQ index is its built position less the popped positions before it (selGone: a
-- frame's few pops). walkQ itself keeps its FIFO order (urgentWalk and the no-car fallback scan it as before).
-- The selection is built only once the frame has admitted more than one mesh, from the keys the scan of that pick
-- recorded (nextWalk(walkQ, true): selRecN, selRecDue) - a heapify, not a sort and not another ranking pass -
-- so a single-import, budget-blocked or idle frame does no selection work at all. A heap, not a sort: a frame
-- pops a handful of meshes, and a full table.sort of a 25,000-entry queue (a Lua comparator) cost more than 20
-- linear scans (tq507 micro-benchmark). (M.update's walk loop reaches the selection's helpers through M rather
-- than as upvalues: LuaJIT caps a function at 60 upvalues and M.update is already at the cap - one more
-- file-scope local it references and the file fails to load, "more than 60 upvalues")
local selQ, selKey, selDueF, selHeap, selGone = {}, {}, {}, {}, {}
local selN, selB, selGoneN, peekI, dueN, selRecN, selRecDue = 0, 0, 0, nil, 0, 0, 0
local selBuild, selPeek, selPop, selDue, selClear
local createQ = {}          -- { key, chunk } FIFO
local deleteQ = {}          -- object ids
local loadedMaterials = false
local anchorId = nil
local far = {}              -- far buildings (server buildings.far_tile): key "a:tx_ty" -> { anchor, id, shape, pos, hidden }
local farSeen = {}          -- far tile keys that arrived (with buildings or none): the skyline tiles' test
local farQ = {}             -- keys of far tiles to make
local lastError = nil
local sinceChange = stopwatch.new()  -- ms since a tile arrived / went or a road was made / deleted
local sinceReload = stopwatch.new()
local collisionDirty = false
local lastReloadAt = -math.huge   -- now() of the last be:reloadCollision (ours or another's): M.ahead
local reloads = 0                 -- be:reloadCollision runs so far (ours or another's): M.reloads
local sinceUrgent = math.huge     -- frames since the last urgent walk import (M.urgentWalk)
local deletesDirty = false  -- only far colliders deleted (and far ghosts dropped) since the last rebuild (RELOAD_DELETES_S)
local dirtyAt = {}          -- far spots where another module changed colliders (markCollisionDirty with a position):
                            -- square "gx_gy" (TILE_M, so far churn stays bounded) -> { solid once reloads reaches,
                            -- square centre x, y } (the centre, not the last spot: collideNear's TILE_M * 0.71
                            -- half-diagonal then covers the whole square, wherever in it the spots fell)
local dirtySrc = {}         -- what set collisionDirty since the last rebuild: source -> count (M.reloadLog)
local function markDirty(src)
  collisionDirty = true
  dirtySrc[src] = (dirtySrc[src] or 0) + 1
end

-- Every road object lives in one SimGroup. A Lua reload (Lua:requestReload) rebuilds the VM without
-- unloading the extensions, so nothing deletes the old objects: 2026-10-11, after a few reloads, 3,558
-- DecalRoads and 120 sidewalk MeshRoads were in the scene for 1,011 + 51 tracked (the user saw fps drop).
-- The group is emptied when this module loads (see the end of the file).
M.GROUP = 'bngEarthRoads'

local function group()
  local g = scenetree.findObject(M.GROUP)
  if not g then
    g = createObject('SimGroup')
    g.canSave = false
    g:registerObject(M.GROUP)
    scenetree.MissionGroup:addObject(g)
  end
  return g
end

-- The buildings' TSStatics (bld, bld2-4, their lean collision mesh, custom 3dmr models) in a SimGroup of their own
-- named as the stock maps name theirs (West Coast's MissionGroup/Buildings; the 2026-11-27 mod-compatibility study:
-- scanners, the editor and other mods look there). Ours: made by us (the bngEarth field); a "Buildings" object some
-- other mod made is left alone and ours stay in M.GROUP.
M.BUILDINGS_GROUP = 'Buildings'
local buildingsId = nil     -- (the group this module state made)
local function ownGroup(g)
  if not g or (g.class or (g.getClassName and g:getClassName())) ~= 'SimGroup' then return false end
  return (buildingsId ~= nil and g:getID() == buildingsId) or g:getField('bngEarth', 0) == '1'
end
local function buildingsGroup()
  local g = scenetree.findObject(M.BUILDINGS_GROUP)
  if g then return ownGroup(g) and g or group() end
  g = createObject('SimGroup')
  g.canSave = false
  g:setField('bngEarth', 0, '1')
  g:registerObject(M.BUILDINGS_GROUP)
  scenetree.MissionGroup:addObject(g)
  buildingsId = g:getID()
  return g
end

-- Objects of a previous Lua state deleted. Returns how many.
function M.sweep()
  if not scenetree.MissionGroup then return 0 end
  local n = 0
  local bg = scenetree.findObject(M.BUILDINGS_GROUP)
  for _, g in pairs({ scenetree.findObject(M.GROUP) or false, ownGroup(bg) and bg or false }) do
    if g then
      local c = g:getCount()
      if c > 0 then g:deleteAllObjects(); n = n + c end
    end
  end
  if n > 0 then be:reloadCollision() end
  return n
end

-- Add-ons hear of the streamed content (api.lua contentChanged, onBeamNGEarthContentChanged): the kind of each part
-- made or deleted and its box. Only the drawn parts: the collision meshes count as 'collision' at the rebuild that puts
-- them in effect. Per object, never per frame.
M.CONTENT_KIND = { bld = 'buildings', bld2 = 'buildings', bld3 = 'buildings', bld4 = 'buildings', road = 'roads',
  walk = 'roads', deck = 'roads', tunnel = 'roads' }
-- (in M: the frame's update is at Lua's upvalue limit)
M._contentObjs = {}         -- object id -> its content kind (so its deletion is heard too)
function M._contentNote(kind, box)
  local api = rawget(_G, 'beamngEarth_api')
  if api and api._contentChanged then pcall(api._contentChanged, kind, box) end
end

-- The road surfaces drawn opaque (2026-10-14): the stock decal materials are all translucent, and inside
-- one road mesh the markings showed only while the engine happened to draw them after the asphalt; with
-- many more translucent objects in view (buildings' windows, signals) they vanished. Opaque asphalt is
-- drawn first, always, and the translucent lines, crossings and gutters over it.
-- The dirt and gravel strips stay translucent (dirtroad.materials.json, from PR #455): an opacity map on their second
-- uv fades their sides and open ends into the ground; the server lists them first in a road mesh, the lines over them.
M.OPAQUE = { 'road_asphalt_2lane', 'italy_cobblestone' }
-- The opaque road surfaces cast no sun shadow (from Madderose's PR #41). Translucent, as the stock decal materials are,
-- they drew none; made opaque (above) they joined the shadow pass: every road tile's mesh drawn into each shadow
-- cascade every frame (the tiles are dynamic TSStatics, no cached shadow map), for a shadow that fell under the road
-- itself. The decks' slabs, the curbs and the sidewalks keep theirs.
M.NO_SHADOW = { 'road_asphalt_2lane', 'italy_cobblestone', 'm_gm_concrete_plain', 'bne_deck_concrete' }

function M.loadWalkMaterials(walk)
  if type(walk) == 'table' and walk.townBrick and not M.townBrickLoaded then
    loadJsonMaterialsFile('/levels/east_coast_usa/art/shapes/buildings/main.materials.json')
    M.townBrickLoaded = true
  end
end

-- Stock materials whose mapTo is not their own name: a mesh finds a material by its mapTo, so a shape naming one of these
-- got the engine's red NO MATERIAL (2026-11-28 report 3: the town sidewalk's patch mark, stock repair1_west_coast_usa
-- has mapTo "unmapped_mat"; 438 "[NO-MATERIAL] Unable to find material mapping" lines in a Fells Point drive).
-- Their mapTo is set to the name once the files are loaded.
M.MAPTO_FIX = { 'repair1_west_coast_usa' }
function M.fixMapTo(find)
  local fixed = 0
  for _, name in ipairs(M.MAPTO_FIX) do
    local m = find(name)
    if m and m:getField('mapTo', 0) ~= name then
      m:setField('mapTo', 0, name); pcall(function() m:flush(); m:reload() end); fixed = fixed + 1
    end
  end
  return fixed
end

local function loadMaterials()
  if loadedMaterials then return end
  for _, f in ipairs(M.MATERIAL_FILES) do loadJsonMaterialsFile(f) end
  for _, f in ipairs(require('beamngEarth/gasstations').MATERIAL_FILES) do loadJsonMaterialsFile(f) end   -- (pumps)
  local fields, order = {}, {}
  for _, name in ipairs(M.OPAQUE) do
    if not fields[name] then fields[name] = {}; order[#order + 1] = name end
    fields[name].translucent = '0'
  end
  for _, name in ipairs(M.NO_SHADOW) do
    if not fields[name] then fields[name] = {}; order[#order + 1] = name end
    fields[name].castShadows = '0'
  end
  for _, name in ipairs(order) do       -- (one reload a material)
    local m = scenetree.findObject(name)
    if m then
      pcall(function()
        for k, v in pairs(fields[name]) do m:setField(k, 0, v) end
        m:flush(); m:reload()
      end)
    end
  end
  pcall(M.fixMapTo, scenetree.findObject)
  local pad = scenetree.findObject('tactile_indicator')    -- curb ramp pads: US truncated domes are yellow
  if pad then pcall(function() pad:setField('baseColorFactor', 0, '0.95 0.78 0.18 1'); pad:flush(); pad:reload() end) end
  loadedMaterials = true
end

local function tileKey(aid, k) return tostring(aid) .. ':' .. tostring(k) end

-- Pooled shape files (server/matslots.py, 2026-10-16: the engine's frame cost grows with every distinct shape file it
-- ever loaded): roads_tile / bldfar_tile carry `slots` {what = {path, serial}}, shape files the server re-uses for
-- later tiles once we report [slot, serial] gone (core.lua pose.slotsGone). A slot goes when its tile is dropped AND
-- its last object is deleted (a collider deleted and made again while the tile lives keeps it).
local session = nil        -- the server session the slots belong to (setSession)
local objSlot = {}         -- object id -> slot number of the pooled file it loaded
local waterSerial, objectWater, waterReleases, waterReloads = 0, {}, {}, 0
local function protectWater(t, data, anchor)
  waterSerial = waterSerial + 1
  t.waterguard = sea.protect(waterSerial, data.waterguard, anchor)
end
local slotLive = {}        -- slot number -> objects alive with it
local slotDropped = {}     -- slot number -> { serial, session } of a dropped tile's slot, reported at its last delete
local slotsGone = {}       -- { n, serial, session } to report
local function slotOf(path) return tonumber(type(path) == 'string' and path:match('/slot_(%d+)%.cdae$') or nil) end

function M.setSession(s) session = s end

-- An object with a pooled shape was made / is deleted.
local function slotMade(id, path, water)
  if water then objectWater[id] = water; sea.retain(water) end
  local n = slotOf(path)
  if not n then return end
  objSlot[id] = n
  slotLive[n] = (slotLive[n] or 0) + 1
end
local function slotObjGone(id)
  if M._cliffEdge then M._cliffEdge.deleted(id) end
  local water = objectWater[id]
  if water then
    objectWater[id] = nil
    waterReleases[#waterReleases + 1] = { water, reloads + 1 }
  end
  local n = objSlot[id]
  if not n then return end
  objSlot[id] = nil
  slotLive[n] = (slotLive[n] or 1) - 1
  if slotLive[n] <= 0 then
    slotLive[n] = nil
    local d = slotDropped[n]
    if d then slotDropped[n] = nil; slotsGone[#slotsGone + 1] = { n, d[1], d[2] } end
  end
end
-- A tile's slot { n, serial, session } is let go: at once if no object has it, else at its last delete.
local function slotDrop(sl)
  if not sl then return end
  if (slotLive[sl[1]] or 0) > 0 then slotDropped[sl[1]] = { sl[2], sl[3] }
  else slotsGone[#slotsGone + 1] = { sl[1], sl[2], sl[3] } end
end
-- Is any mesh file a tile's parts (and exact variants) are made from gone? A server restart sends the same content
-- again (its hash h), whose objects the tile keeps, but the new server deletes the old run's session folder their
-- files were in: the objects showed nothing after the next reload of their shapes (the Stelvio's summit buildings,
-- 2026-10-31: three restarts in an evening, every building of the pass gone; their world box 0..2 m at the origin).
-- Such a tile is made again from the new message.
local function filesGone(parts, exact)
  for _, p in pairs(parts or {}) do
    local sh = type(p) == 'table' and p.shape
    if type(sh) == 'string' and sh ~= '' and not FS:fileExists(sh) then return true end
  end
  for _, sh in pairs(exact or {}) do
    if type(sh) == 'string' and sh ~= '' and not FS:fileExists(sh) then return true end
  end
  return false
end
-- The slots of msg.slots[what] as { n, serial, session } (nil: not pooled).
local function msgSlot(msg, what)
  local e = type(msg.slots) == 'table' and msg.slots[what]
  if type(e) ~= 'table' then return nil end
  local n, serial = slotOf(e[1]), tonumber(e[2])
  if not n or not serial then return nil end
  return { n, serial, session, path = e[1] }
end

-- The [slot, serial] pairs gone since the last call, for server session `sess`.
function M.takeSlotsGone(sess)
  if #slotsGone == 0 then return {} end
  local out = {}
  for _, g in ipairs(slotsGone) do if g[3] ~= nil and g[3] == sess then out[#out + 1] = { g[1], g[2] } end end
  slotsGone = {}
  return out
end

-- Every [slot, serial] held for session `sess` (hello after a reconnect): live tiles' slots and dropped ones whose
-- objects are not deleted yet.
function M.slotsHeld(sess)
  local out = {}
  for _, t in pairs(tiles) do
    for _, sl in pairs(t.slots or {}) do if sl[3] == sess then out[#out + 1] = { sl[1], sl[2] } end end
  end
  for _, f in pairs(far) do
    if f.slot and f.slot[3] == sess then out[#out + 1] = { f.slot[1], f.slot[2] } end
    for _, p in pairs(f.parts or {}) do
      if p.slot and p.slot[3] == sess then out[#out + 1] = { p.slot[1], p.slot[2] } end
    end
  end
  for n, d in pairs(slotDropped) do if d[2] == sess then out[#out + 1] = { n, d[1] } end end
  return out
end

local function now() return os.clock() * 1000 end

-- (TRACE_TAIL, tq527: one line per walk made, for a traced teleport run; off = one table-field test per walk, nothing else.
-- The flag and the line function are fields of M, not locals: M.update already holds 60 upvalues, LuaJIT's limit, and a
-- local more fails the module's load. On: require('beamngEarth/roads').setTraceTail(true) from run_lua,
-- tools/teleport_time.py --trace-tail)
M.traceTail = false
function M.setTraceTail(on) M.traceTail = on == true end
function M.traceWalk(what, kind, ms, lane, left)
  log('I', 'beamngEarth', string.format('tail walk what=%s kind=%s ms=%.1f lane=%s left=%d', tostring(what), tostring(kind),
    ms, tostring(lane), left))
end

-- a tile's track mesh is cut into "rail", "rail2", "rail3" (server railways.split_mesh: 16-bit indices); with a lean
-- "railcol" (and its "railcol2", "railcol3") they only render
local function isRailDrawn(what) return what == 'rail' or what == 'rail2' or what == 'rail3' end
function M.isRailCol(what) return what == 'railcol' or what == 'railcol2' or what == 'railcol3' end
local function hasRailCol(tbl, withShape)
  if type(tbl) ~= 'table' then return false end
  if not withShape then return tbl.railcol ~= nil or tbl.railcol2 ~= nil or tbl.railcol3 ~= nil end
  return (type(tbl.railcol) == 'table' and tbl.railcol.shape ~= nil)
    or (type(tbl.railcol2) == 'table' and tbl.railcol2.shape ~= nil)
    or (type(tbl.railcol3) == 'table' and tbl.railcol3.shape ~= nil)
end

-- Main-thread cost of each kind of unit (n, total ms, worst ms) since the level loaded: road chunks, deletes, each
-- mesh kind of a road tile (road, walk, bld, bldcol, deck ...), far building tiles, collision reloads. status().units
local unitStats = {}
local unitLog = {}       -- the last UNIT_LOG units: { kind, ms, shape } (status().unitLog)
M.UNIT_LOG = 400
local function noteUnit(kind, ms, shape)
  unitLog[#unitLog + 1] = { kind, ms, shape }
  if #unitLog > M.UNIT_LOG then table.remove(unitLog, 1) end
  local u = unitStats[kind]
  if not u then u = { n = 0, ms = 0, max = 0 }; unitStats[kind] = u end
  u.n, u.ms = u.n + 1, u.ms + ms
  if ms > u.max then u.max = ms end
  -- the last big unit, for a hitch's context (core.perfContext: the perf log's "roads 168 ms" frame of a London drive
  -- was one be:reloadCollision of 165 ms, the engine's own "collision reloaded" line said, 2026-11-12)
  if ms >= M.BIG_UNIT_MS then
    local b = M.lastBig or {}
    b.kind, b.ms, b.at = kind, ms, os.clock()
    M.lastBig = b
  end
  -- (one slow unit in the game's log: players' logs named "roads 80-220 ms" hitches but not what, 2026-11-04)
  if ms >= M.SLOW_UNIT_MS then
    log('I', 'beamngEarth', string.format('roads: slow unit %s %.0f ms%s', tostring(kind), ms,
      shape and (' (' .. tostring(shape) .. ')') or ''))
  end
end
M.SLOW_UNIT_MS = 60
M.BIG_UNIT_MS = 20          -- (M.lastBig: { kind, ms, at = os.clock() } of the last unit this slow or slower)

-- A dropped road geotile's building shapes stay drawn until a far LOD of their cell is made to take over, or the same
-- tile's new content shows its own (M.stepRetiring): then they are hidden and the far one shown in the same frame.
-- Before (2026-11-21) they waited in the delete queue, the far tile hidden 3 more frames, then made (LAZY_FAR_PARTS
-- had not made it under the near buildings): a hole of a few frames to a second at every tile left behind, and a tile
-- re-sent with new content drew its old and new buildings together for a while. At most RETIRE_MAX_S.
local retiring = {}         -- { gkey, ids, at } in drop order
M.RETIRE_MAX_S = 5
local function retireNear(t)
  if not t.geo or not M.farGeo or not M._owns then return false end
  local ids = {}
  local function take(id) if id and M._owns(id) then ids[#ids + 1] = id; return true end return false end
  for _, w in ipairs({ 'bld', 'bld2', 'bld3', 'bld4' }) do
    if take(t[w]) then t[w] = nil end
    if t.oldPart and take(t.oldPart[w]) then t.oldPart[w] = nil end
  end
  if t.custom then
    local keep = {}
    for _, id in ipairs(t.custom) do if not take(id) then keep[#keep + 1] = id end end
    t.custom = keep
  end
  if #ids == 0 then return false end
  local o = scenetree.findObjectById(ids[1])
  if o and not M.nearPlayer(o:getPosition(), M.DROP_WAIT_M) then     -- (a teleport's leftovers: nothing to hand over)
    for _, id in ipairs(ids) do deleteQ[#deleteQ + 1] = id end
    return true
  end
  retiring[#retiring + 1] = { gkey = t.gkey, ids = ids, at = now() }
  M._markSquare(M._squareOf(t.gkey) or '')      -- (its far tile, waiting unmade under them: made now, hidden)
  return true
end

local function dropTile(key)
  local t = tiles[key]
  if not t then return end
  retireNear(t)
  if t.hedgeKey then require('beamngEarth/trees').dropKey(t.hedgeKey) end
  for _, sl in pairs(t.slots or {}) do slotDrop(sl) end
  for w, v in pairs(t.oldSkin or {}) do       -- (a geotile's previous skin and replaced parts: road geotiles below)
    if type(w) == 'string' and w:sub(1, 2) == 's:' then slotDrop(v) else deleteQ[#deleteQ + 1] = v end
  end
  for _, id in pairs(t.oldPart or {}) do deleteQ[#deleteQ + 1] = id end
  for _, sl in pairs(t.oldPartSlot or {}) do slotDrop(sl) end
  t.oldSkin, t.oldPart, t.oldPartSlot = nil, nil, nil
  for _, id in ipairs(t.objs) do deleteQ[#deleteQ + 1] = id end
  if t.custom then                      -- our 3dmr models of the old content (a re-sent tile left them in place:
    for _, id in ipairs(t.custom) do      -- two bridges z-fighting on top of each other after a teleport/rebase)
      deleteQ[#deleteQ + 1] = id
    end
  end
  if t.walk then deleteQ[#deleteQ + 1] = t.walk end
  if t.road then deleteQ[#deleteQ + 1] = t.road end
  if t.puddle then deleteQ[#deleteQ + 1] = t.puddle end
  if t.bank then deleteQ[#deleteQ + 1] = t.bank end      -- (the snowbanks: left behind, one a tile, on a drive in snow)
  if t.deck then deleteQ[#deleteQ + 1] = t.deck end
  if t.modelRamp then deleteQ[#deleteQ + 1] = t.modelRamp end
  if t.modelRampCol then deleteQ[#deleteQ + 1] = t.modelRampCol end
  for _, w in ipairs(withStreamParts({ 'bld', 'bld2', 'bld3', 'bld4', 'bldcol', 'walkcol', 'tunnel', 'barrier', 'rail', 'rail2', 'rail3', 'railcol', 'railcol2', 'railcol3', 'buscol' })) do if t[w] then deleteQ[#deleteQ + 1] = t[w] end end
  if t.wire then deleteQ[#deleteQ + 1] = t.wire end
  for _, w in ipairs(M.SIGN_WHATS) do if t[w] then deleteQ[#deleteQ + 1] = t[w] end end
  if t.signs then deleteQ[#deleteQ + 1] = t.signs end
  -- and its meshes not made yet (from KyzoFox's 1.5.4, PR #64): a tile sent again under the same key left its old
  -- walkQ / held / createQ entries, which were then made for the new tile from pooled shape paths that had just been
  -- reported gone and refilled with another tile's shape: that tile's buildings drawn here at its ground height (houses
  -- floating in the sky near Cleburne, AL, 2026-10-19)
  local function purge(list)
    local keep = {}
    for _, q in ipairs(list) do if q.key ~= key then keep[#keep + 1] = q end end
    return keep
  end
  parked, walkQ, held, createQ = purge(parked), purge(walkQ), purge(held), purge(createQ)
  if t.props then require('beamngEarth/trees').dropKey((key:gsub(':', ':p', 1))) end
  if t.guardrails then require('beamngEarth/trees').dropKey((key:gsub(':', ':g', 1))) end
  if t.props then require('beamngEarth/nightlights').dropKey(key) end
  if t.talus then require('beamngEarth/trees').dropKey((key:gsub(':', ':t', 1))) end
  if t.park then require('beamngEarth/parking').dropKey(key) end
  if t.speedTraps then speedtraps.dropKey(key) end
  if t.fuel then require('beamngEarth/gasstations').dropKey(key) end
  if t.sound then require('beamngEarth/ambience').dropSpaces(key) end
  if t.wells then require('beamngEarth/pumpjacks').dropKey(key) end
  if t.turbines then require('beamngEarth/windturbines').dropKey(key) end
  railparts.drop(key)
  M.railplace.drop(key)
  sea.release(t.waterguard)
  tiles[key] = nil
  if t.cliffEdge then M._cliffEdge.changed(t.cliffEdge.links, tiles, walkQ) end
end

-- A far tile's street lamps (server buildings.far_lamps: { {x, y, z}, ... }, the far and skyline tiles' streets past
-- the road tiles; the user, 2026-10-27: "extend the street and window lights as far as the buildings render"): glow
-- rows of trees.lua's lampglow group (drawn at night only) while the tile shows, one trees tile per 256 m square
-- (its distance rings and caps; ranks hashed under the farthest ring's 0.2: every one shown, a cap thinning evenly).
M.FAR_LAMP_GROUPS = { 'lampglow' }
local function farLamps(key, f, on)
  if on == (f.lampKeys ~= nil) then return end
  local ok, trees = pcall(require, 'beamngEarth/trees')
  if not ok then return end
  if not on then
    for _, k in ipairs(f.lampKeys) do trees.dropKey(k) end
    f.lampKeys = nil
    return
  end
  local by, tag = {}, 'FL' .. tostring(key):gsub('[^%w]', '') .. '|'
  for i, p in ipairs(f.lamps) do
    if type(p) == 'table' and p[1] and p[2] and p[3] then
      local k = tag .. math.floor(p[1] / 256) .. '_' .. math.floor(p[2] / 256)
      by[k] = by[k] or {}
      by[k][#by[k] + 1] = { 0, p[1], p[2], p[3], 0, 1, 1, ((i * 7919) % 997) / 997 * 0.19 }
    end
  end
  f.lampKeys = {}
  for k, rows in pairs(by) do
    trees.onRows(f.anchor, k, rows, M.FAR_LAMP_GROUPS)
    f.lampKeys[#f.lampKeys + 1] = f.anchor .. ':' .. k
  end
end

-- Hide outgoing geometry now. Deletion still uses the frame budget. (Also a near tile's part whose replacement is made:
-- an exact variant's old shape and an old skin's road mesh stood drawn in the same place as the new one until the
-- delete queue reached them, z-fighting, 2026-11-21.)
local function retireFar(id)
  local o = scenetree.findObjectById(id)
  if o then o:setHidden(true) end
  deleteQ[#deleteQ + 1] = id
end
M._retire = retireFar

-- Every road not of anchor aid goes (a new anchor: the server re-sends its tiles).
local function switchAnchor(aid)
  if aid == anchorId then return end
  anchorId = aid
  speedtraps.resetMotion()
  for key, t in pairs(tiles) do
    if t.anchor ~= aid and not t.ghost and not t.geo then dropTile(key) end   -- (geotiles: M.replace)
  end
  for key, f in pairs(far) do
    if f.anchor ~= aid and not f.ghost and not f.geo then      -- (far geotiles: M.replace)
      farLamps(key, f, false)
      if f.id then retireFar(f.id) end
      slotDrop(f.slot)
      far[key] = nil
    end
  end
  for key in pairs(farSeen) do
    if string.sub(key, 1, #tostring(aid) + 1) ~= tostring(aid) .. ':' and not (far[key] and far[key].geo) then
      farSeen[key] = nil
    end
  end
  local keep = {}
  for _, q in ipairs(createQ) do if tiles[q.key] then keep[#keep + 1] = q end end
  createQ = keep
  keep = {}
  for _, q in ipairs(walkQ) do if tiles[q.key] then keep[#keep + 1] = q end end
  walkQ = keep
end

-- The DecalRoads' depth bias: in the stock maps' range (0 to 0.05: West Coast USA 0.05 on its lines and wear, Italy
-- 0.0015 on every decal; the vanilla roads study 2026-11-19); it was 0.1 (2026-10-11, from when the asphalt itself was
-- a DecalRoad over coarse ground tiles), twice the stock maps' largest.
M.DECAL_BIAS = '0.05'

-- Pure: the DecalRoad fields of a chunk (name, value), in order.
function M.fieldsFor(chunk)
  return {
    { 'material', chunk.m }, { 'textureLength', tostring(chunk.tl or 10) },
    { 'renderPriority', tostring(chunk.p or 20) }, { 'drivability', '-1' }, { 'improvedSpline', 'true' },
    { 'overObjects', 'false' }, { 'distanceFade', M.FADE }, { 'decalBias', M.DECAL_BIAS },
  }
end

-- The collision radius around the player (m): COLLIDE_LEAD_S of driving at its speed, within COLLIDE_M.
function M.collideRadius(speed)
  return math.max(M.COLLIDE_M[1], math.min(M.COLLIDE_M[2], (speed or 0) * M.COLLIDE_LEAD_S))
end

local lastRadius = M.COLLIDE_M[1]
local foci = {}             -- other vehicles' collision islands { x, y, r } (M.setFoci)
local collisionfoci = require('beamngEarth/collisionfoci')
local lastSpeed = 0
local holdActive = false
local swapQuiet = nil       -- { frames left, stopwatch } after a terrain swap (M.terrainSwapped)    -- core's drop hold: the game paused, the car frozen where it was dropped (M.setHold)
local lastDir = nil         -- unit { x, y } of the player's motion at FAST_MS or more, else nil
local orderDir = nil        -- ... at ORDER_MS or more (nextWalk, urgentWalk)
-- Use the fast collision radius along the road ahead, with one tile of lateral clearance.
-- Nearby turns keep the all-round collision island.
function M.radiusToward(p, cx, cy, radius, dir)
  if not dir then return radius end
  local dx, dy = cx - p.x, cy - p.y
  local d = math.sqrt(dx * dx + dy * dy)
  -- Beyond the all-round island, load a tile-wide corridor. A 45-degree
  -- cone made colliders hundreds of metres off the freeway on every rebuild.
  if d <= M.TILE_M or (dx * dir.x + dy * dir.y >= 0.7071 * d
      and math.abs(dx * dir.y - dy * dir.x) <= M.TILE_M) then return radius end
  return math.min(radius, M.COLLIDE_M[1])
end
-- Pure: how far (m) behind a car at p heading along unit dir the near edge of the square of half-side half centred on
-- (cx, cy) is, along dir (<= 0: level with the car or ahead of it).
function M.behindBy(p, dir, cx, cy, half)
  local along = (cx - p.x) * dir.x + (cy - p.y) * dir.y
  return -along - half * (math.abs(dir.x) + math.abs(dir.y))
end

-- Pure: the heading kept for the BEHIND rule after a COLLIDE_CHECK_S poll. st = { dir, slowMs, x, y } (updated in place);
-- (x, y): the car now, (vx, vy): its velocity, dtMs since the last poll, hold: a drop hold is on.
function M.behindStep(st, x, y, vx, vy, dtMs, hold)
  local sp = math.sqrt(vx * vx + vy * vy)
  local jumped = st.x ~= nil and dtMs > 0 and
    math.sqrt((x - st.x) ^ 2 + (y - st.y) ^ 2) > sp * dtMs / 1000 + M.BEHIND_JUMP_M
  st.x, st.y = x, y
  if hold or jumped then st.dir, st.slowMs = nil, 0; return st end
  if sp >= M.BEHIND_MIN_MS then
    st.dir, st.slowMs = { x = vx / sp, y = vy / sp }, 0
  elseif st.dir then
    if sp >= 1 and vx * st.dir.x + vy * st.dir.y < -0.5 * sp then st.dir, st.slowMs = nil, 0   -- (back along it)
    else
      st.slowMs = (st.slowMs or 0) + dtMs
      if st.slowMs > M.BEHIND_SLOW_S * 1000 then st.dir, st.slowMs = nil, 0 end
    end
  end
  return st
end
local behindState = { dir = nil, slowMs = 0 }
-- The player's kept heading for the BEHIND rule (unit { x, y }; nil: none, colliders all round). trees.lua reads it.
function M.behindDir() return M.BEHIND and behindState.dir or nil end

-- Is tile t behind the moving car (BEHIND: no colliders made; with extra, the drop and dirt tests, BEHIND_HYST_M more)?
local function behindTile(p, t, extra)
  local dir = M.behindDir()
  if not dir then return false end
  return M.behindBy(p, dir, t.cx, t.cy, M.TILE_M * 0.5) >= M.BEHIND_M + (((extra or 0) > 0) and M.BEHIND_HYST_M or 0)
end

-- Is tile t's centre within the collision radius of the player? (no car or no centre: yes)
function M.collideNear(t, extra)
  if not t or not t.cx then return true end
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not veh then return true end
  local p = veh:getPosition()
  local r = M.radiusToward(p, t.cx, t.cy, lastRadius, lastDir)
  local bdir = (M.AHEAD_LEAD_S or 0) > 0 and M.behindDir()
  if bdir then
    local ahead = math.min(M.AHEAD_MAX_M, lastSpeed * M.AHEAD_LEAD_S)
    if ahead > r then r = math.max(r, M.radiusToward(p, t.cx, t.cy, ahead, bdir)) end
  end
  if not behindTile(p, t, extra) and M.nearPlayer(vec3(t.cx, t.cy, 0), r + (extra or 0) + M.TILE_M * 0.71) then
    return true
  end
  -- or near another vehicle's collision island (collisionfoci.lua: other players' cars, traffic)
  return #foci > 0 and collisionfoci.near(foci, t.cx, t.cy, (extra or 0) + M.TILE_M * 0.71) or false
end

-- Other vehicles' collision foci (collisionfoci.lua, through core.lua): their tiles' colliders are made too.
function M.setFoci(f) foci = f or {} end

-- A colliding object of tile t was made or swapped in: the prompt rebuild flag (collisionDirty) only when the tile
-- can matter to a collision island now (M.collideNear: the player's COLLIDE_M reach and the foci, a tile of margin).
-- Far road geotiles churn (the server rebuilds them; parked at 0 mph for an hour at dev.212, 1,489 rebuilt tiles,
-- most 7-15 km out, kept something dirty in every RELOAD_EVERY_S window: a 70-640 ms `slow unit reloadCollision`
-- every 6.1 s with nothing near the car changed). Their dirt waits on the tile instead (t.colDirty: solid once
-- `reloads` reaches it) and is promoted when the player comes near (updateCollideRange, the COLLIDE_CHECK_S poll);
-- any rebuild before that makes the collider solid anyway, be:reloadCollision being global.
local function markTileCollider(t)
  if not t or M.collideNear(t, M.TILE_M) then markDirty('tile')
  else t.colDirty = reloads + 1 end
end

-- Every COLLIDE_CHECK_S: parked colliders whose tile came near queued; far tiles' colliders dropped.
local function updateCollideRange()
  local dtMs = sinceCollideCheck()
  if dtMs < M.COLLIDE_CHECK_S * 1000 then return end
  sinceCollideCheck = stopwatch.new()
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  local v = veh and veh.getVelocity and veh:getVelocity()
  local sp = v and math.sqrt(v.x * v.x + v.y * v.y) or 0
  if veh and v then
    local pos = veh:getPosition()
    M.behindStep(behindState, pos.x, pos.y, v.x, v.y, dtMs, holdActive)
  else behindState.dir, behindState.slowMs, behindState.x = nil, 0, nil end
  lastRadius = M.collideRadius(sp)
  lastSpeed = sp
  lastDir = sp >= M.FAST_MS and { x = v.x / sp, y = v.y / sp } or nil
  orderDir = sp >= math.min(M.ORDER_MS or M.FAST_MS, M.FAST_MS) and sp > 0 and { x = v.x / sp, y = v.y / sp } or nil
  if #parked > 0 then
    local keep = {}
    for _, q in ipairs(parked) do
      local t = tiles[q.key]
      if t then
        if M.collideNear(t) then walkQ[#walkQ + 1] = q else keep[#keep + 1] = q end
      end
    end
    parked = keep
  end
  for sq, d in pairs(dirtyAt) do      -- other modules' deferred spots (markCollisionDirty with a position)
    if reloads >= d[1] then dirtyAt[sq] = nil
    elseif M.collideNear({ cx = d[2], cy = d[3] }, M.TILE_M) then dirtyAt[sq] = nil; markDirty('spot') end
  end
  local dropped = nil       -- ids of colliders dropped here (BEHIND / UNCOLLIDE_M): none of them is due any more
  for key, t in pairs(tiles) do
    if t.colDirty then      -- deferred collider dirt (markTileCollider): solid after any rebuild, promoted near
      if reloads >= t.colDirty then t.colDirty = nil
      elseif M.collideNear(t, M.TILE_M) then t.colDirty = nil; markDirty('tileNear') end
    end
    if t.cq and not M.collideNear(t, M.UNCOLLIDE_M) then
      for what, q in pairs(t.cq) do
        if t[what] then
          farDeletes[t[what]] = true; dropped = dropped or {}; dropped[t[what]] = true
          deleteQ[#deleteQ + 1] = t[what]; t[what] = nil
        end
        if not t.ghost then parked[#parked + 1] = q end   -- a ghost's queue entries are the old frame's
      end
      t.cq = nil
    end
  end
  if dropped and #newColliders > 0 then
    local keep = {}
    for _, c in ipairs(newColliders) do if not dropped[c[1]] then keep[#keep + 1] = c end end
    newColliders = keep
  end
end

local function isCollider(o)
  local c = o.class or (o.getClassName and o:getClassName())
  if c == 'MeshRoad' then return true end
  return c == 'TSStatic' and o:getField('collisionType', 0) ~= 'None'
end

-- collide: true ('Visible Mesh Final'), a collision type name, or false / nil (render only); bld: a building's
-- (into the Buildings group)
local function registerWalk(o, walk, collide, bld, deckPiece)
  o:setField('shapeName', 0, walk.shape)
  if walk.noShadow then o:setField('castShadows', 0, '0') end
  -- 'Visible Mesh Final' (the engine's own suggestion: 'Performance: Mesh is using visible collision ... switch the
  -- mesh to Visible Mesh Final'); the same collision (in-game rays, 2026-10-17)
  o:setField('collisionType', 0, type(collide) == 'string' and collide or (collide and 'Visible Mesh Final' or 'None'))
  o:setField('decalType', 0, 'None')
  o:setField('dynamic', 0, 'true')    -- no redraw of the cached sun shadow map for each tile (farfield.lua spawn)
  o.canSave = false
  o:setPosition(vec3(walk.pos[1], walk.pos[2], walk.pos[3]))
  local registered = o:registerObject('')
  if deckPiece and registered == false then error('could not register ' .. walk.shape) end
  if walk.rot then        -- (a geotile's part: placed from its tile's frame, M.geoWalk)
    local r = walk.rot
    o:setPosRot(walk.pos[1], walk.pos[2], walk.pos[3], r[1], r[2], r[3], r[4])
  end
  if bld then buildingsGroup():addObject(o) else group():addObject(o) end
  return o:getID()
end

local function createWalk(walk, collide, bld, deckPiece)
  if deckPiece and not FS:fileExists(walk.shape) then error('missing deck collider ' .. walk.shape) end
  require('beamngEarth/texdbg').log('shape', walk.shape)
  local o = createObject('TSStatic')
  if not deckPiece then return registerWalk(o, walk, collide, bld) end
  local ok, id = pcall(registerWalk, o, walk, collide, bld, true)
  if ok and id and id ~= 0 then return id end
  -- Registration or placement may already have added this object to the scene.
  pcall(function() o:delete() end)
  error(ok and ('invalid deck collider ' .. walk.shape) or id)
end

-- A custom 3dmr mesh (server/threedmr.py, tile field "b3dmr" {shape, pos, col}): already at its correct ground
-- height (pos z0 is 0), spawned at pos as-is like a bld / walk TSStatic. Colliding (the models stand in the
-- way of driving, not just decoration), except a model bridge's own drawn mesh (col false: the car drives on
-- its invisible "_deck" slab instead). Returns the object's id.
local function spawnCustom(key, shape, pos, rot, col)
  local t = tiles[key]
  if not t then return end
  local content = readFile(CUSTOM_MATERIALS_PATH)
  if content ~= customMaterialsContent then
    customMaterialsContent = content
    local ok, err = pcall(loadJsonMaterialsFile, CUSTOM_MATERIALS_PATH)
    if not ok then log('E', 'beamngEarth', 'roads: three_dmr materials load failed: ' .. tostring(err)) end
  end
  -- a "_deck" shape (an invisible collision-only plate: cdae collision_only) needs collisionType
  -- 'Collision Mesh', not 'Visible Mesh Final' (which would collide with a drawn detail it has none of)
  local collide = string.find(shape, '_deck', 1, true) and 'Collision Mesh' or col ~= false
  local walk = { shape = shape, pos = pos }
  if rot then walk.rot = rot end
  local building = col ~= false and not shape:find('_deck', 1, true)
  local id = createWalk(walk, collide, building)
  t.custom = t.custom or {}
  t.custom[#t.custom + 1] = id
  -- Custom buildings replace the procedural footprints under them. Bridge
  -- sections are render-only with a separate invisible deck collider.
  if building then
    M._buildingMade(id, t, key)
    M._contentObjs[id] = 'buildings'
    M._contentNote('buildings', objectBox(id))
  end
  if collide then markTileCollider(t) end
  return id
end

local function createChunk(chunk)
  local r = createObject('DecalRoad')
  for _, f in ipairs(M.fieldsFor(chunk)) do r:setField(f[1], 0, f[2]) end
  r.canSave = false
  r:registerObject('')
  group():addObject(r)
  for _, n in ipairs(chunk.n) do r:insertNodeNoRegen(vec3(n[1], n[2], n[3]), chunk.w, -1) end
  r:regenerate()
  return r:getId()
end

-- Road geotiles (server --geo-tiles on, hello.roadGeo = M.ROAD_GEO; .claude/work/geotiles_plan.md phase 1c): a road
-- tile keyed 'g17_x_y' (geotile.lua) whose CONTENT (buildings and their collision mesh, decks, tunnels, rails, wires,
-- street furniture and guard rails, parking spots, gas stations, pump jacks, sound spaces) is in the tile's own frame
-- and belongs to no anchor: it stays across rebases and teleports near, each shape placed into the current anchor's
-- world at its pivot (setPosRot: geotile.placement, rigid; a tall part the rigid move would leave off comes as its
-- "exact variant" from the server, roads_exact), each row mapped exactly (geotile.apply). Its SKIN (the draped road
-- mesh, plazas, sidewalks and their collision) follows the anchor's 2 m lattice and height quantum: a skin per anchor
-- (roads_skin), the old one kept, moved and lifted q/2 + SKIN_LIFT_M (no poke-through on the new block) until the
-- new one is made. M.replace(anchor) re-places everything at a rebase (core.lua finishRebase): no ghosts, colliders
-- and slots kept.
M.ROAD_GEO = 1
M.SKIN_LIFT_M = 0.003
M.geoStats = { tiles = 0, kept = 0, replaced = 0, skins = 0, skinSwaps = 0, exact = 0, exactBase = 0 }
local geotile = require('beamngEarth/geotile')
local geodesy = require('beamngEarth/geodesy')
local anchorObj = nil       -- the current anchor (geodesy) the geotiles are placed into (M.update, onTile)
M.CONTENT_WHATS = { 'signs', 'deck', 'bld', 'bld2', 'bld3', 'bld4', 'bldcol', 'wire', 'tunnel', 'rail', 'rail2', 'rail3', 'railcol', 'railcol2', 'railcol3', 'buscol' }
M.SKIN_WHATS = { 'road', 'walk', 'walkcol', 'puddle', 'bank', 'modelRamp', 'modelRampCol' }     -- (puddle: shown only while wet, M.setPuddles; bank: winter W3's snowbanks, render only, with winter on; modelRamp, modelRampCol: the approaches of an imported bridge, drawn and solid)

local swapState = nil        -- a generation swap being staged: { gen, parts, tiles } (M.swapBegin)
local swapBack = nil         -- a rollback's collision still to come: { reloaded, frames } (M.swapUndo)

local function geoKey(gkey) return 'g:' .. tostring(gkey) end
M.geoKey = geoKey

function M.cliffPiecesReady(key, aid)
  local t = tiles[geotile.isKey(key) and geoKey(key) or tileKey(aid, key)]
  if not t then return false end
  for _, what in ipairs(M.CLIFF_WHATS) do
    if (t.parts or t.cliffParts or {})[what] and (not t[what] or not scenetree.findObjectById(t[what])) then
      return false
    end
  end
  return true
end

-- A geotile's placement of a part (its pivot) into anchor a: { pl = geotile.placement, xf = rigid transform, q }.
local function partPlacement(t, a, pivot)
  local pl = geotile.placement(t.frame, a, 0, 0, pivot or 0)
  local xf = geodesy.transformOf(pl.r, pl.t)
  local qx, qy, qz, qw = xf:beamngQuat()
  return { pl = pl, xf = xf, q = { qx, qy, qz, qw }, inv = xf:inverse() }
end

-- Pure-ish: tile t's placements into anchor a (each part's at its pivot, the rows' at the tile's), its centre.
function M.placeGeoTile(t, a)
  t.anchorObj = a
  t.pls = {}
  for what, p in pairs(t.parts or {}) do t.pls[what] = partPlacement(t, a, p.pivot) end
  t.rowPl = partPlacement(t, a, t.rowPivot or 0)
  local cx, cy = geotile.apply(t.rowPl.pl, 0, 0, t.rowPivot or 0)
  t.cx, t.cy = cx, cy
end

-- Rows of a road tile's content mapped into its placement (exact: geotile.apply with the shear): parking spots
-- [x, y, z, heading], pump jacks [x, y, z, yaw], sound rows (flat, 8 a row: kind, x, y, z, l, w, h, yaw rad),
-- station records (props / areas pos + yaw, area icons), furniture rows [group, x, y, z, yaw, ...] (the lamps).
local function mapPt(pl, p)
  local x, y, z = geotile.apply(pl, p[1], p[2], p[3])
  return { x, y, z }
end
function M.mapRows(pl, rows, xi, yawi, rad)
  if type(rows) ~= 'table' then return rows end
  local dyaw = geotile.yawOf(pl)
  if rad then dyaw = math.rad(dyaw) end
  local out = {}
  for i, r in ipairs(rows) do
    if type(r) == 'table' then
      local n = {}
      for k, v in pairs(r) do n[k] = v end
      if type(r[xi]) == 'number' and type(r[xi + 1]) == 'number' and type(r[xi + 2]) == 'number' then
        n[xi], n[xi + 1], n[xi + 2] = geotile.apply(pl, r[xi], r[xi + 1], r[xi + 2])
      end
      if yawi and type(r[yawi]) == 'number' then n[yawi] = r[yawi] + dyaw end
      out[i] = n
    else
      out[i] = r
    end
  end
  return out
end
function M.mapFlat(pl, flat, stride, xi, yawi)
  if type(flat) ~= 'table' then return flat end
  local out, dyaw = {}, math.rad(geotile.yawOf(pl))
  for i = 1, #flat do out[i] = flat[i] end
  for b = 0, #flat - stride, stride do
    out[b + xi], out[b + xi + 1], out[b + xi + 2] = geotile.apply(pl, flat[b + xi], flat[b + xi + 1], flat[b + xi + 2])
    if yawi then out[b + yawi] = flat[b + yawi] + dyaw end
  end
  return out
end
function M.mapStations(pl, recs)
  if type(recs) ~= 'table' then return recs end
  local dyaw = geotile.yawOf(pl)
  local out = {}
  for i, r in ipairs(recs) do
    local n = {}
    for k, v in pairs(r) do n[k] = v end
    n.props, n.areas = {}, {}
    for j, p in ipairs(r.props or {}) do
      local q = {}
      for k, v in pairs(p) do q[k] = v end
      if type(p.pos) == 'table' then q.pos = mapPt(pl, p.pos) end
      if type(p.yaw) == 'number' then q.yaw = p.yaw + dyaw end
      n.props[j] = q
    end
    for j, a in ipairs(r.areas or {}) do
      local q = {}
      for k, v in pairs(a) do q[k] = v end
      if type(a.pos) == 'table' then q.pos = mapPt(pl, a.pos) end
      if type(a.icon) == 'table' then q.icon = mapPt(pl, a.icon) end
      if type(a.yaw) == 'number' then q.yaw = a.yaw + dyaw end
      n.areas[j] = q
    end
    out[i] = n
  end
  return out
end

-- A mapped turbine's identity and dimensions stay intact; only its base and heading belong to the anchor.
function M.mapTurbines(pl, recs)
  local out, dyaw = {}, geotile.yawOf(pl)
  for i, r in ipairs(type(recs) == 'table' and recs or {}) do
    if type(r) == 'table' then
      local n = {}
      for k, v in pairs(r) do n[k] = v end
      if type(r.x) == 'number' and type(r.y) == 'number' and type(r.z) == 'number' then
        n.x, n.y, n.z = geotile.apply(pl, r.x, r.y, r.z)
      end
      if type(r.yaw) == 'number' then n.yaw = r.yaw + dyaw end
      out[i] = n
    end
  end
  return out
end

local function hedgeRows(key, t, data, anchorId, tileKey)
  if type(data.hedges) ~= 'table' or type(data.hedges.items) ~= 'table' then return end
  local function visible(on)
    if tiles[key] ~= t then return false end
    if on then
      local count = 0
      for what in pairs(t.geo and t.parts or data) do
        if what:match('^hedgeStock%d*$') then
          count = count + 1
          local id = t[what] or (t.oldPart and t.oldPart[what])
          if not (id and scenetree.findObjectById(id)) then return false end
        end
      end
      if count == 0 then return false end
    end
    t.stockVisible = on
    for what, id in pairs(t) do
      if type(what) == 'string' and what:match('^hedgeStock%d*$') and type(id) == 'number' then
        local obj = scenetree.findObjectById(id)
        if obj then obj:setHidden(on) end
      end
    end
    for what, id in pairs(t.oldPart or {}) do
      if what:match('^hedgeStock%d*$') then
        local obj = scenetree.findObjectById(id)
        if obj then obj:setHidden(on) end
      end
    end
    return true
  end
  local trees = require('beamngEarth/trees')
  if t.geo then
    trees.onGeoHedges('h' .. t.gkey, t.gkey, data.hedges.items, data.hedges.groups,
      t.frame, t.rowPivot or 0, t.anchorObj, visible)
    t.hedgeKey = 'g:h' .. t.gkey
  else
    trees.onHedges(anchorId, 'h' .. tostring(tileKey), data.hedges.items, data.hedges.groups, visible)
    t.hedgeKey = anchorId .. ':h' .. tostring(tileKey)
  end
end

-- The rows of tile t (key) handed to their modules, mapped into its current placement (made: replaced in place).
local function geoRows(key, t, data, replacing)
  local pl = t.rowPl.pl
  if not replacing and type(data.talus) == 'table' and type(data.talus.items) == 'table' then
    require('beamngEarth/trees').onGeoRows('t'..t.gkey, t.gkey, data.talus.items, data.talus.groups, 17,
      t.frame, t.rowPivot or 0, t.anchorObj)
    t.talus = true
  end
  if type(data.props) == 'table' and type(data.props.items) == 'table' then   -- street lights, poles (trees.lua)
    -- (at a rebase trees.lua places its own geotiles: trees.transform)
    if not replacing then
      -- the town signs' faces: their Materials and shapes first (townsigns.lua)
      if type(data.townsigns) == 'table' then
        require('beamngEarth/townsigns').register(require('beamngEarth/trees'), data.townsigns)
      end
      require('beamngEarth/trees').onGeoRows('p' .. t.gkey, t.gkey, data.props.items, data.props.groups, nil,
        t.frame, t.rowPivot or 0, t.anchorObj)
    end
    require('beamngEarth/nightlights').onRows(key, M.mapRows(pl, data.props.items, 2, 5), data.props.groups)
    t.props = true
  end
  if not replacing then hedgeRows(key, t, data) end
  if type(data.guardrails) == 'table' and type(data.guardrails.items) == 'table' and #data.guardrails.items > 0 then
    if not replacing then
      require('beamngEarth/trees').onGeoRows('g' .. t.gkey, t.gkey, data.guardrails.items, data.guardrails.groups,
        17, t.frame, t.rowPivot or 0, t.anchorObj)
    end
    t.guardrails = true
    t.guardrailRows = #data.guardrails.items
  end
  if type(data.park) == 'table' and data.park[1] then
    require('beamngEarth/parking').onRows(t.anchor, key, M.mapRows(pl, data.park, 1, 4))
    t.park = true
  end
  if type(data.speedTraps) == 'table' and data.speedTraps[1] then
    local rows = M.mapRows(pl, data.speedTraps, 2, 5)
    speedtraps.onRows(key, M.mapRows(pl, rows, 8))
    t.speedTraps = true
  end
  if type(data.fuel) == 'table' and data.fuel[1] then
    require('beamngEarth/gasstations').onRows(t.anchor, key, M.mapStations(pl, data.fuel))
    t.fuel = true
  end
  if type(data.wells) == 'table' and data.wells[1] then
    local pj = require('beamngEarth/pumpjacks')
    local rows = M.mapRows(pl, data.wells, 1, 4)
    if t.wells and pj.placeRows then pj.placeRows(key, rows) else pj.onRows(key, rows) end
    t.wells = true
  end
  local turbines = require('beamngEarth/windturbines')
  local turbineRows = M.mapTurbines(pl, data.turbines)
  if replacing then turbines.placeRows(key, turbineRows) else turbines.onRows(key, turbineRows) end
  t.turbines = #turbineRows > 0
  if type(data.sound) == 'table' and data.sound[1] then
    local amb = require('beamngEarth/ambience')
    local flat = M.mapFlat(pl, data.sound, 8, 2, 8)
    if t.sound and amb.placeSpaces then amb.placeSpaces(key, flat) else amb.onSpaces(key, flat) end
    t.sound = true
  end
end

-- Previous cached manifests may have merged several short hold boxes into a
-- single piece on a slope. Use the original deck and its local heights.
local function discardCoarsePieces(data)
  if data.deckCol1 and data.colliders and type(data.colliders.deck) == 'table'
      and #data.colliders.deck > #M.DECK_PIECES then
    for _, w in ipairs(M.DECK_PIECES) do data[w], data.colliders[w] = nil, nil end
  end
end

local function geoRenderOnly(what, t)
  local parts = t.parts
  return (what == 'deck' and parts.deckCol1 ~= nil and not t.deckFallback)
    or (M._cliffsOn and (M.isCliff(what) or M.isCliffStrip(what))) or what == 'wire' or what == 'signs'
    or (M._boundariesOn and M.isHedge(what)) or (parts.bldcol ~= nil and what:sub(1, 3) == 'bld' and what ~= 'bldcol')
    or (hasRailCol(parts) and isRailDrawn(what))
end

-- A swapped deck follows the same distance-parking rules as a freshly made deck.
local function trackInstalledDeck(key, t)
  local q = { key = key, tile = t, what = 'deck', geo = true, renderOnly = geoRenderOnly('deck', t) }
  if not q.renderOnly then
    t.cq = t.cq or {}
    t.cq.deck = q
    t.colWant.deck = true
  end
end

-- The mesh parts of geotile t queued (each its placement's, made by update); t.exactShape[what]: its exact variant.
local function queueGeoParts(key, t, data)
  for _, what in ipairs(M.CONTENT_WHATS) do
    if t.parts[what] and not t[what] then
      local q = { key = key, what = what, tile = t, geo = true,
        renderOnly = geoRenderOnly(what, t) }
      if not q.renderOnly then t.colWant[what] = true end
      if q.renderOnly or M.collideNear(t) then walkQ[#walkQ + 1] = q else parked[#parked + 1] = q end
    end
  end
end

-- The shape a geotile's part shows now: its exact variant for this anchor, else its base.
local function partShape(t, what)
  return (t.exactShape and t.exactShape[what]) or (t.parts[what] and t.parts[what].shape)
end

-- Rail pieces solid only some of the time (railparts.lua): where a tile's routes are in the world, the vehicles that may
-- run on them, and a made piece turned on or off (in effect with the next collision rebuild).
local function railPlace(t)
  local pos = t.railPos or { 0, 0 }
  if not t.geo then
    local moved = t.railMoved         -- (a ghost: the rebases since it was made, M.transform)
    return function(x, y, z)
      x, y = x + pos[1], y + pos[2]
      for _, xf in ipairs(moved or {}) do x, y, z = xf:apply(x, y, z) end
      return x, y, z
    end, moved or t
  end
  if not t.rowPl then return nil end
  local pl = t.rowPl.pl
  return function(x, y, z) return geotile.apply(pl, x + pos[1], y + pos[2], z) end, t.rowPl
end
local function railVehicles()
  local out = {}
  for i = 0, be:getObjectCount() - 1 do
    local o = be:getObject(i)
    if o and o:getActive() then
      local p, d = o:getPosition(), o:getDirectionVector()
      local l = math.sqrt(d.x * d.x + d.y * d.y)
      if l > 0.2 then
        local v, box = o:getVelocity(), o:getSpawnWorldOOBB()
        local h, c = box:getHalfExtents(), box:getCenter()
        out[#out + 1] = { id = o:getID(), x = p.x, y = p.y, z = p.z, dx = d.x / l, dy = d.y / l, vx = v.x, vy = v.y,
          -- (its position is a node of it, not always its middle)
          half = math.max(h.x, h.y) + math.sqrt((c.x - p.x) ^ 2 + (c.y - p.y) ^ 2) }
      end
    end
  end
  return out
end
function M.stepRails(dt)
  if M.railsHeld then return end        -- (core: the vehicles are not where the tracks are yet, or the 3D map is elsewhere)
  if railparts.count() > 0 then railparts.update(dt, railVehicles, railPlace) end
end
-- The collision a piece is made with, as the routes are set; nil: what is no such piece.
function M.railGate(key, what)
  return railparts.SET[what] and (railparts.solid(key, what) and 'Collision Mesh' or 'None') or nil
end
railparts.onSet = function(t, what, solid)
  local o = t[what] and scenetree.findObjectById(t[what])
  if not o then return end
  local want = solid and 'Collision Mesh' or 'None'
  if o:getField('collisionType', 0) == want then return end
  o:setField('collisionType', 0, want)
  markDirty('rails')
end
-- (a key) The next railway switch ahead of the player's train set the other way.
function M.throwRailSwitch()
  if M.railsHeld then return end
  local own = be:getPlayerVehicle(0)
  local v
  for _, c in ipairs(own and railparts.count() > 0 and railVehicles() or {}) do if c.id == own:getID() then v = c end end
  local vel = v and own:getVelocity()
  local way = v and railparts.throw(v, vel.x, vel.y)
  local i18n = require('beamngEarth/i18n')
  if way == 'left' then railparts.say(i18n.t('hud.railSwitchLeft', nil, 'Next railway switch: left'))
  elseif way == 'right' then railparts.say(i18n.t('hud.railSwitchRight', nil, 'Next railway switch: right'))
  else railparts.say(i18n.t('hud.railNoSwitch', nil, 'No railway switch ahead')) end
  return way
end

-- (a key, the radial menu) The player's vehicle and what is coupled to it (couplings: rebase.couplings) set on the nearest
-- free track, again: on the next one (railplace.lua). Returns 'placed', the gauge and the couplings to attach again; else
-- 'walking' / 'none' / 'loading' (a nearer track is not solid yet).
M.LOST_M = 30           -- m between the two halves of a coupling: a wagon lost on the way, not one that came off here
function M.putOnRails(couplings, geodesy)
  local lead = be:getPlayerVehicle(0)
  if not lead or require('beamngEarth/collisionfoci').isWalker(lead) then return 'walking' end
  local mp = rawget(_G, 'MPVehicleGE')
  local function own(id)
    if type(mp) ~= 'table' or type(mp.isOwn) ~= 'function' then return true end
    local ok, v = pcall(mp.isOwn, id)
    return ok and v == true
  end
  if not own(lead:getID()) then return 'walking' end
  -- the train: what hangs on the player's vehicle, and on that
  local cars, vehs, index, i = {}, {}, {}, 1
  local function take(veh)
    if index[veh:getID()] then return end
    cars[#cars + 1], vehs[#vehs + 1] = M.railplace.describe(veh), veh
    index[veh:getID()] = #cars
  end
  -- m between a coupling's two halves (the game keeps one that broke in its list)
  local gaps = {}
  local function gapOf(c)
    if gaps[c] == nil then
      local ok, d = pcall(function()
        local a, b = scenetree.findObjectById(c.veh), scenetree.findObjectById(c.trailer)
        return (a:getPosition() + a:getNodePosition(c.node) - b:getPosition() - b:getNodePosition(c.trailerNode)):length()
      end)
      gaps[c] = ok and d or false
    end
    return gaps[c]
  end
  take(lead)
  while cars[i] do
    for _, c in ipairs(couplings or {}) do
      local other = c.veh == cars[i].id and c.trailer or c.trailer == cars[i].id and c.veh
      local veh = other and not index[other] and own(other) and scenetree.findObjectById(other)
      if veh and (gapOf(c) or math.huge) < M.LOST_M then take(veh) end
    end
    i = i + 1
  end
  -- the closest couplings first, one way from car to car: what is left over is one that broke before
  local close, joints, kept, group = {}, {}, {}, {}
  for k, c in ipairs(couplings or {}) do
    if index[c.veh] and index[c.trailer] and (gapOf(c) or math.huge) < M.LOST_M then close[#close + 1] = { c = c, k = k } end
  end
  table.sort(close, function(p, q)
    local d, e = math.floor(gapOf(p.c) * 20), math.floor(gapOf(q.c) * 20)
    if d ~= e then return d < e end
    return p.k < q.k
  end)
  for k = 1, #cars do group[k] = k end
  for _, e in ipairs(close) do
    local c = e.c
    local a, b = index[c.veh], index[c.trailer]
    local sa, sb = a and M.railplace.along(vehs[a], cars[a], c.node), b and M.railplace.along(vehs[b], cars[b], c.trailerNode)
    if sa and sb and group[a] ~= group[b] then
      joints[#joints + 1], kept[#kept + 1] = { a = a, b = b, sa = sa, sb = sb }, c
      local from, to = group[b], group[a]
      for k = 1, #cars do if group[k] == from then group[k] = to end end
    end
  end
  require('beamngEarth/rebase').markCoupledEnds(kept)
  local others = {}
  for k = 0, be:getObjectCount() - 1 do
    local o = be:getObject(k)
    if o and o:getActive() and not index[o:getID()] and not require('beamngEarth/collisionfoci').isWalker(o) then
      local d, box = o:getDirectionVector(), o:getSpawnWorldOOBB()
      local h, c, l = box:getHalfExtents(), box:getCenter(), math.max(math.sqrt(d.x * d.x + d.y * d.y), 1e-3)
      others[#others + 1] = { id = o:getID(), x = c.x, y = c.y, z = c.z, dx = d.x / l, dy = d.y / l, long = h.y, wide = h.x }
    end
  end
  -- (a tile's rails carry nothing before a collision rebuild has seen them)
  local got, waiting = M.railplace.press(cars, joints, cars[1].pos, cars[1].f, others, function(t)
    local apply, tag = railPlace(t)
    local ready = t.railcol ~= nil
    for w in pairs(t.colWant or {}) do
      if w:find('^railcol%d*$') and (not t[w] or ((t.colAt and t.colAt[w]) or math.huge) >= lastReloadAt) then ready = false end
    end
    return apply, tag, ready
  end)
  if not got then return waiting and 'loading' or 'none' end
  for _, to in ipairs(got.cars) do
    local veh = vehs[index[to.car.id]]
    local xf = geodesy.transformOf(M.railplace.turn(to.car, to), { 0, 0, 0 })
    local qx, qy, qz, qw = xf:beamngQuat()
    local x, y, z = to.pos[1], to.pos[2], to.pos[3]
    local ok, m = pcall(function() return quat(veh:getSpawnWorldOOBB():getMatrix():toQuatF()) end)
    veh:setClusterPosRelRot(-1, x, y, z, qx, qy, qz, qw)          -- (rebase.lua: the turn is about its position)
    veh:applyClusterVelocityScaleAdd(-1, 0, 0, 0, 0)
    -- (a reset puts it back here, not where it was spawned: as rebase.updateResetState)
    if ok and m then
      local rx, ry, rz, rw = geodesy.quatMul(m.x, m.y, m.z, m.w, qx, qy, qz, qw)
      pcall(veh.setOriginalTransform, veh, x, y, z, rx, ry, rz, rw)
    end
  end
  return 'placed', got.gauge, kept
end

-- A geotile's part as createWalk takes it: its shape, placed (position and rotation).
function M.geoWalk(t, what)
  local p = t.parts[what]
  local pp = t.pls and t.pls[what]
  if not p or not pp then return nil end
  local x, y, z = pp.xf:apply(p.pos[1], p.pos[2], p.pos[3])
  return { shape = partShape(t, what), pos = { x, y, z }, rot = pp.q }
end

-- Server message `roads_tile` for a geotile key: its content (data: the JSON; frame, h, slots, exact).
function M.onGeoTile(msg, currentAnchor, a)
  a = a or anchorObj
  if not a then return false end
  anchorObj = a
  local ok, data = true, msg.data
  if type(data) ~= 'table' then ok, data = pcall(jsonDecode, readFile(msg.path) or '') end
  if not ok or type(data) ~= 'table' then
    lastError = 'unreadable road geotile ' .. tostring(msg.path)
    return false
  end
  discardCoarsePieces(data)
  local key = geoKey(msg.key)
  local old = tiles[key]
  local h = msg.h or data.h
  if old and old.geo and h and old.h == h and not filesGone(old.parts, old.exactShape) then
    -- the same content again (a server restart): its objects stay; the new message's slots are not used
    if type(msg.slots) == 'table' then
      for w in pairs(msg.slots) do slotDrop(msgSlot(msg, w)) end
    end
    old.anchor, old.orphan = currentAnchor, nil
    -- (its furniture and guard rails again where trees.lua has them no more: a disconnect clears them all, trees.clear;
    -- the poles near the car were gone after a server restart, their wires, part of the tile, still up: the Stelvio,
    -- 2026-10-31)
    local T = require('beamngEarth/trees')
    if type(data.props) == 'table' and type(data.props.items) == 'table' and not T.hasGeo('p' .. old.gkey) then
      T.onGeoRows('p' .. old.gkey, old.gkey, data.props.items, data.props.groups, nil, old.frame, old.rowPivot or 0,
        old.anchorObj)
    end
    if type(data.guardrails) == 'table' and type(data.guardrails.items) == 'table' and #data.guardrails.items > 0
        and not T.hasGeo('g' .. old.gkey) then
      T.onGeoRows('g' .. old.gkey, old.gkey, data.guardrails.items, data.guardrails.groups, 17, old.frame,
        old.rowPivot or 0, old.anchorObj)
    end
    if type(data.talus) == 'table' and type(data.talus.items) == 'table' and not T.hasGeo('t'..old.gkey) then
      T.onGeoRows('t'..old.gkey, old.gkey, data.talus.items, data.talus.groups, 17,
        old.frame, old.rowPivot or 0, old.anchorObj)
      old.talus = true
    end
    if type(data.hedges) == 'table' and not T.hasGeo('h' .. old.gkey) then hedgeRows(key, old, data) end
    M.geoStats.kept = M.geoStats.kept + 1
    return true
  end
  local frame = geotile.frameOf({ frame = msg.frame or data.frame, key = msg.key })
  if not frame then lastError = 'road geotile without a frame: ' .. tostring(msg.key); return false end
  -- A changed tile follows its committed deck. Transfer the installed object
  -- across replacement so a busy creation queue cannot open a collision gap.
  local installed
  if old and old.deckFor and old.deckFor == h and old.deck and type(msg.exact) == 'table'
      and old.exactShape.deck == msg.exact.deck and type(data.deck) == 'table' and data.deck.shape
      and type(data.deck.pos) == 'table' then
    installed, old.deck = old.deck, nil
  end
  if old then dropTile(key) end
  local t = { anchor = currentAnchor, geo = true, gkey = msg.key, frame = frame, h = h, objs = {}, queued = 0,
    colliders = {}, slots = {}, at = now(), colWant = {}, parts = {}, exactShape = {}, exactOf = {} }
  -- (its buildings and their footprint share, server blockworker: the scene complexity, M.scene)
  if type(data.scene) == 'table' and type(data.scene[1]) == 'number' then
    t.sceneN, t.sceneCover = data.scene[1], tonumber(data.scene[2]) or 0
  end
  local cols = type(data.colliders) == 'table' and data.colliders or {}
  local pivots, np = 0, 0
  for _, what in ipairs(M.CONTENT_WHATS) do
    local e = data[what]
    if type(e) == 'table' and e.shape and type(e.pos) == 'table' then
      local sl = msgSlot(msg, what)
      t.parts[what] = { shape = sl and sl.path or e.shape, pos = e.pos, pivot = tonumber(e.pivot) or 0,
        relief = tonumber(e.relief) or 0 }
      if sl then t.slots[what] = sl end
      if cols[what] then t.colliders[what] = cols[what] end
      if not M.DECK_PIECE_SET[what] and not railparts.SET[what] then   -- count the deck once in the furniture pivot
        pivots, np = pivots + (tonumber(e.pivot) or 0), np + 1
      end
    else
      slotDrop(msgSlot(msg, what))
    end
  end
  for what, path in pairs(type(msg.exact) == 'table' and msg.exact or {}) do
    if t.parts[what] and type(path) == 'string' then
      local sl = msgSlot(msg, 'x:' .. what)
      t.exactShape[what] = sl and sl.path or path
      t.exactOf[what] = currentAnchor
      if sl then t.slots['x:' .. what] = sl end
    else
      slotDrop(msgSlot(msg, 'x:' .. what))
    end
  end
  if installed then
    t.deck = installed
    trackInstalledDeck(key, t)
  end
  t.rowPivot = np > 0 and pivots / np or 0
  t.data = data
  protectWater(t, data, a)
  M.placeGeoTile(t, a)
  tiles[key] = t
  railparts.add(key, t, data.railRoutes)
  M.railplace.add(key, t, data.railRoutes)
  sinceChange = stopwatch.new()
  -- the tile's baked 3dmr.eu models: their pos is in the tile's own frame, transformed
  -- into the current anchor's world exactly like the content parts (M.geoWalk's xf)
  -- (only here: geoRows runs again at every rebase, and spawning there left a second, untransformed copy of every
  -- model - the doubled objects and the flickering double bridge; M.replace moves these ones instead)
  if type(data.b3dmr) == 'table' then
    t.customAt = {}
    local bridgePl
    for _, ci in ipairs(data.b3dmr) do
      if type(ci) == 'table' and type(ci.shape) == 'string' and type(ci.pos) == 'table' then
        if ci.bridge and not bridgePl then bridgePl = partPlacement(t, a, 0) end
        local pp = t.pls.bld or t.rowPl
        if ci.bridge then pp = bridgePl end
        local pos = { ci.pos[1], ci.pos[2], ci.pos[3] or 0 }
        local x, y, z = pp.xf:apply(pos[1], pos[2], pos[3])
        local id = spawnCustom(key, ci.shape, { x, y, z }, pp.q, ci.col)
        if id then t.customAt[#t.customAt + 1] = { id = id, pos = pos, bridge = ci.bridge } end
      end
    end
  end
  geoRows(key, t, data)
  queueGeoParts(key, t, data)
  if M._projected and t.parts.cliff then
    local links = M._cliffEdge.neighbours(t.gkey)
    if links then
      t.cliffEdge = { links = links, spec = data.cliff.edge }
    end
  end
  if M.onKeepupTile then M.onKeepupTile(t, false) end
  M.geoStats.tiles = M.geoStats.tiles + 1
  return true
end

-- Receipt requests belong to the exact skin object. Failed or parked parts keep
-- pending above zero, so the server's ordinary recovery sends remain available.
function M.skinReceipts(aid)
  if not M._skinReceipts then return end
  local out
  for t, skin in pairs(M._skinReceipts) do
    if t.skin ~= skin or skin.anchor ~= aid or tiles[geoKey(t.gkey)] ~= t or swapState then
      M._skinReceipts[t] = nil
    elseif skin.pending == 0 and t.queued == 0 then
      out = out or {}
      out[#out + 1] = skin.receipt
      M._skinReceipts[t] = nil
      if #out == 128 then break end
    end
  end
  if not next(M._skinReceipts) then M._skinReceipts = nil end
  return out
end

-- Server message `roads_skin` {anchorId, key, data / path, slots}: the draped surfaces of a geotile for this anchor.
-- The old skin's objects stay until the new ones are made (per part; what the new skin lacks: with its road mesh).
function M.onSkin(msg, currentAnchor)
  local t = tiles[geoKey(msg.key)]
  local function release()
    if type(msg.slots) == 'table' then for w in pairs(msg.slots) do slotDrop(msgSlot(msg, w)) end end
    -- (a skin of the running generation swap that cannot be staged: the swap must not commit without it)
    if msg.swap ~= nil and swapState and swapState.gen == msg.swap then
      swapState.failed = 'skin ' .. tostring(msg.key) .. ' could not be staged'
    end
  end
  if not t or msg.anchorId ~= currentAnchor then release(); return false end
  local ok, data = true, msg.data
  if type(data) ~= 'table' then ok, data = pcall(jsonDecode, readFile(msg.path) or '') end
  if not ok or type(data) ~= 'table' then release(); lastError = 'unreadable road skin ' .. tostring(msg.path); return false end
  -- a generation swap's skin (msg.swap, M.swapBegin): staged. Its parts are made hidden and without collision, the
  -- old skin stays as it is, and M.swapCommit shows them all in the frame the swap's terrain is committed
  local stage = msg.swap ~= nil and swapState ~= nil and swapState.gen == msg.swap
  if msg.swap ~= nil and not stage then release(); return false end     -- (a swap given up meanwhile: not wanted)
  if stage then
    if swapState.tiles[t] then
      -- Replace only the hidden candidate. Keep the original live skin and
      -- its slots for commit or undo, even if part creation was half finished.
      local keep = {}
      for _, p in ipairs(swapState.parts) do
        if p.t == t and not p.q.deckStage then
          deleteQ[#deleteQ + 1] = p.id
          swapState.made = swapState.made - 1
          swapState.expect = swapState.expect - 1
        else keep[#keep + 1] = p end
      end
      swapState.parts = keep
      for _, w in ipairs(M.SKIN_WHATS) do
        t[w] = nil
        if t.slots[w] then slotDrop(t.slots[w]); t.slots[w] = nil end
      end
    end
    swapState.skins = swapState.skins + 1
    if not swapState.tiles[t] then
      swapState.tiles[t] = { skin = t.skin, walk = t.colliders.walk, walkcol = t.colliders.walkcol,
        wantWalk = t.colWant.walk, wantWalkcol = t.colWant.walkcol, wantRamp = t.colWant.modelRampCol,
        rampSolid = t.modelRampSolid, rampReload = t.modelRampReload, previousRamp = t.previousRamp }
    end
  end
  -- the previous skin: its objects kept as the old ones (swapped as the new are made), its queue entries gone
  t.oldSkin = t.oldSkin or {}
  for _, w in ipairs(M.SKIN_WHATS) do
    if t[w] then
      if t.oldSkin[w] then deleteQ[#deleteQ + 1] = t.oldSkin[w] end
      t.oldSkin[w] = t[w]
      t[w] = nil
    end
    if t.cq then t.cq[w] = nil end
    if t.slots[w] then t.oldSkin['s:' .. w] = t.slots[w]; t.slots[w] = nil end
  end
  for _, id in ipairs(t.objs) do deleteQ[#deleteQ + 1] = id end
  t.objs, t.queued = {}, 0
  local function purge(list)
    local keep = {}
    for _, q in ipairs(list) do
      if not (q.tile == t and q.skin) then keep[#keep + 1] = q
      elseif stage and q.stage == msg.swap then swapState.expect = swapState.expect - 1 end
    end
    return keep
  end
  walkQ, parked, held, createQ = purge(walkQ), purge(parked), purge(held), purge(createQ)
  local cols = type(data.colliders) == 'table' and data.colliders or {}
  t.colliders.walk, t.colliders.walkcol = cols.walk, cols.walkcol
  t.colWant.walk, t.colWant.walkcol = nil, nil
  t.colWant.modelRampCol = nil
  local pv = type(data.pivot) == 'table' and data.pivot or {}
  t.skin = { anchor = msg.anchorId, anchorObj = anchorObj, pending = 0,
    pivot = { tonumber(pv[1]) or t.cx or 0, tonumber(pv[2]) or t.cy or 0, tonumber(pv[3]) or 0 }, q = tonumber(data.q) or 0 }
  local road = type(data.road) == 'table' and data.road.shape and type(data.road.pos) == 'table' and data.road
  M.loadWalkMaterials(data.walk)
  if data.localMaterials then
    loadMaterials()
    require('beamngEarth/roadstate').loadSkinMaterials(data.localMaterials)
  end
  -- (the local road state's skins name its level materials: made before any of their parts, winterroad.lua)
  if data.rs then pcall(function() require('beamngEarth/winterroad').loadLevels() end) end
  local leanWalk = type(data.walkcol) == 'table' and data.walkcol.shape ~= nil
  for _, what in ipairs(M.SKIN_WHATS) do
    local w = data[what]
    local sl = msgSlot(msg, what)
    if M._cliffsOn and M.isCliffStrip(what) and not require('beamngEarth/cliffcontact').ready then w = nil end
    if type(w) == 'table' and w.shape and type(w.pos) == 'table' then
      local spots = what == 'puddle' and type(w.spots) == 'table' and w.spots or nil   -- (aquaplane.lua)
      if sl then w = { shape = sl.path, pos = w.pos }; t.slots[what] = sl end
      t.skin[what] = { shape = w.shape, pos = w.pos, spots = spots }
      local q = { key = geoKey(msg.key), walk = w, what = what, tile = t, skin = true,
        renderOnly = (M._cliffsOn and M.isCliffStrip(what)) or what == 'road' or what == 'puddle' or what == 'bank'
          or what == 'modelRamp' or (leanWalk and what == 'walk'), stage = stage and msg.swap or nil }
      if not q.renderOnly then t.colWant[what] = true end
      t.skin.pending = t.skin.pending + 1
      if stage then swapState.expect = swapState.expect + 1 end
      -- (a staged part is always made now, far colliders too: all of the swap's ground is committed in one frame)
      if stage or q.renderOnly or what == 'modelRampCol' or M.collideNear(t) then
        walkQ[#walkQ + 1] = q
      else
        parked[#parked + 1] = q
      end
    else
      slotDrop(sl)
    end
  end
  if not road and type(data.chunks) == 'table' then       -- (no road mesh: DecalRoads, as an anchor tile's)
    for _, c in ipairs(data.chunks) do createQ[#createQ + 1] = { key = geoKey(msg.key), chunk = c, skin = true, tile = t } end
    t.queued = #data.chunks
  end
  if t.skin.pending == 0 and not stage then M.dropOldSkin(t) end
  if type(msg.skinReceipt) == 'string' and t.queued == 0 and not stage then
    t.skin.receipt = msg.skinReceipt
    M._skinReceipts = M._skinReceipts or setmetatable({}, { __mode = 'k' })
    M._skinReceipts[t] = t.skin
  end
  if M.onKeepupTile then M.onKeepupTile(t, true) end
  M.geoStats.skins = M.geoStats.skins + 1
  sinceChange = stopwatch.new()
  return true
end

-- A generation swap (server earthd Connection.stale_swap; swapgen.lua, core.lua 'swap_begin' / 'swap_end' /
-- 'swap_abort'): the server shows a place from its last version and, once this version is built, swaps the ground that
-- changed. NOTHING of the new ground may show or collide beside the old:
--   staged     skins sent with `swap = gen` (onSkin): their parts are made under the governor as ever, but hidden and
--              with collisionType None, the old skin untouched. Every part expected is counted, every part made too,
--              and anything that goes wrong (an unreadable skin, a tile gone, a shape that cannot be made) marks the
--              swap failed: swapStaged -> ready, failed.
--   committed  swapCommit, the frame swapgen commits the swap's terrain: the old parts hidden and out of the collision,
--              the new ones shown and given theirs. The old objects are KEPT (swapUndo puts them back when the terrain
--              import fails or the collision never comes), and a collision rebuild is forced as soon as the terrain
--              swap's quiet frames are over: swapSettled says when it ran and a frame has passed (the static
--              collision of the new skins and the terrain's are both in effect; the car is held meanwhile, swapgen).
--   finished   swapFinish: the old objects go (under the governor: they are hidden already).
-- swapAbort drops what was staged before a commit: the old skin is the tile's again.
function M.swapBegin(gen)
  if swapState then
    if swapState.committed then M.swapUndo(swapState.gen) else M.swapAbort(swapState.gen) end
  end
  swapState = { gen = gen, parts = {}, tiles = {}, decks = {}, skins = 0, expect = 0, made = 0 }
end

-- The server sends each winning exact once, immediately before the final count.
function M.onStageDeck(msg, currentAnchor)
  local sw = swapState
  if not sw or sw.gen ~= msg.swap or sw.committed then return false end
  local key = geoKey(msg.key)
  local t = tiles[key]
  local part = t and (msg.pos and { pos = msg.pos, pivot = msg.pivot } or t.parts.deck)
  if msg.anchorId ~= currentAnchor or type(msg.path) ~= 'string' or not part or type(part.pos) ~= 'table'
      or type(part.pos[1]) ~= 'number' or type(part.pos[2]) ~= 'number' or type(part.pos[3]) ~= 'number'
      or (part.pivot ~= nil and type(part.pivot) ~= 'number') or sw.decks[t] then
    sw.failed = 'invalid staged deck ' .. tostring(msg.key)
    return false
  end
  local pp = partPlacement(t, t.anchorObj, part.pivot)
  local x, y, z = pp.xf:apply(part.pos[1], part.pos[2], part.pos[3])
  local deck = { path = msg.path, h = msg.h, anchor = currentAnchor, key = key }
  sw.decks[t] = deck
  walkQ[#walkQ + 1] = { key = key, tile = t, what = 'deck', stage = sw.gen, deckStage = deck,
    renderOnly = geoRenderOnly('deck', t), walk = { shape = msg.path, pos = { x, y, z }, rot = pp.q } }
  sw.expect, sw.skins = sw.expect + 1, sw.skins + 1
  return true
end

-- (ready, failed): ready once every staged part of swap gen is made (the queues hold none, every part expected was
-- made, and skins, when given, is the number of skins staged: the server's count); failed: why it cannot be committed.
function M.swapStaged(gen, skins)
  if not swapState or swapState.gen ~= gen then return false, 'no such swap' end
  if swapState.failed then return false, swapState.failed end
  for _, q in ipairs(walkQ) do if q.stage == gen then return false end end
  for _, q in ipairs(held) do if q.stage == gen then return false end end
  if swapState.made ~= swapState.expect then
    swapState.failed = string.format('%d of %d parts made', swapState.made, swapState.expect)
    return false, swapState.failed
  end
  for t, deck in pairs(swapState.decks) do
    if tiles[deck.key] ~= t or not deck.id or not scenetree.findObjectById(deck.id) then
      return false, 'staged deck disappeared'
    end
  end
  if skins ~= nil and skins ~= swapState.skins then return false end     -- (some still on their way)
  return true, nil, next(swapState.decks) ~= nil
end

-- The parts staged for swap gen (0: nothing of the skins changed).
function M.swapCount(gen)
  return (swapState and swapState.gen == gen) and #swapState.parts or 0
end

local function oldCollide(t, w)     -- the collisionType an old skin part had (as the creation loop gave it)
  if w == 'walkcol' or w == 'modelRampCol' then return 'Collision Mesh' end
  if w == 'walk' and not (t.oldSkin and t.oldSkin.walkcol) then return 'Visible Mesh Final' end
  return 'None'
end

function M.swapCommit(gen)
  if not swapState or swapState.gen ~= gen or swapState.committed then return false end
  local sw = swapState
  -- the old skins' objects out of sight and out of the collision first, then the new ones in
  for t in pairs(sw.tiles) do
    if t.oldSkin then
      for _, w in ipairs(M.SKIN_WHATS) do
        local o = t.oldSkin[w] and scenetree.findObjectById(t.oldSkin[w])
        if o then o:setHidden(true); o:setField('collisionType', 0, 'None') end
      end
    end
  end
  for t, deck in pairs(sw.decks) do
    deck.old, deck.previous = t.deck, t.oldPart and t.oldPart.deck
    deck.shape, deck.of, deck.slot = t.exactShape.deck, t.exactOf.deck, t.slots['x:deck']
    deck.cq, deck.waiting, deck.objects = t.cq and t.cq.deck, {}, {}
    for _, queue in ipairs({ walkQ, parked, held }) do
      for i = #queue, 1, -1 do
        local q = queue[i]
        if q.tile == t and q.what == 'deck' then
          deck.waiting[#deck.waiting + 1] = table.remove(queue, i)
        end
      end
    end
    for _, id in ipairs({ deck.old or false, deck.previous or false }) do
      local o = id and scenetree.findObjectById(id)
      if o then
        deck.objects[id] = { o:isHidden(), o:getField('collisionType', 0) }
        o:setHidden(true); o:setField('collisionType', 0, 'None')
      end
    end
    t.deck, t.exactShape.deck, t.exactOf.deck = deck.id, deck.path, deck.anchor
    t.slots['x:deck'] = nil
    if t.cq then t.cq.deck = nil end  -- keep the installed collider out of the distance-parking queue until finish
  end
  for _, p in ipairs(sw.parts) do
    local o = scenetree.findObjectById(p.id)
    if o then
      if p.collide then o:setField('collisionType', 0, p.collide) end
      o:setHidden(p.what == 'puddle' and not M.puddlesShown)
    end
    if p.collide and p.t[p.what] == p.id then
      markTileCollider(p.t)
      if not p.q.deckStage then newColliders[#newColliders + 1] = { p.id, p.q, objectBox(p.id) } end
      p.t.colAt = p.t.colAt or {}; p.t.colAt[p.what] = now()
    end
  end
  markDirty('swap')
  sw.committed, sw.reloaded, sw.frames = true, false, 0     -- (the update forces a collision rebuild: swapSettled)
  sinceChange = stopwatch.new()
  return true
end

-- Has the collision rebuild after swap gen's commit run, and a frame passed since (it is in effect a frame later)?
function M.swapSettled(gen)
  return swapState ~= nil and swapState.gen == gen and swapState.committed == true and swapState.reloaded == true
    and swapState.frames >= 1
end

-- The commit stands: the old skins' objects go.
function M.swapFinish(gen)
  if not swapState or swapState.gen ~= gen or not swapState.committed then return false end
  local sw = swapState
  swapState = nil
  for t, deck in pairs(sw.decks) do
    for id in pairs(deck.objects) do deleteQ[#deleteQ + 1] = id end
    slotDrop(deck.slot)
    if t.oldPart then t.oldPart.deck = nil end
    if t.oldPartSlot then slotDrop(t.oldPartSlot.deck); t.oldPartSlot.deck = nil end
    trackInstalledDeck(deck.key, t)
    t.deckFor = deck.h
  end
  for t in pairs(sw.tiles) do M.dropOldSkin(t) end       -- (deleted under the governor: hidden already)
  M.geoStats.swaps = (M.geoStats.swaps or 0) + 1
  sinceChange = stopwatch.new()
  return true
end

local function swapRestore(sw)      -- the staged parts go, each tile's skin is the one of before again
  local function purge(list)
    local keep = {}
    for _, q in ipairs(list) do if q.stage ~= sw.gen then keep[#keep + 1] = q end end
    return keep
  end
  walkQ, parked, held = purge(walkQ), purge(parked), purge(held)
  for _, p in ipairs(sw.parts) do deleteQ[#deleteQ + 1] = p.id end
  for t, undo in pairs(sw.tiles) do
    for _, w in ipairs(M.SKIN_WHATS) do
      if t.slots[w] then slotDrop(t.slots[w]); t.slots[w] = nil end
      t[w] = t.oldSkin and t.oldSkin[w] or nil
      if t.oldSkin and t.oldSkin['s:' .. w] then t.slots[w] = t.oldSkin['s:' .. w] end
      if t.cq then t.cq[w] = nil end
    end
    t.oldSkin = nil
    t.skin = undo.skin
    t.colliders.walk, t.colliders.walkcol = undo.walk, undo.walkcol
    t.colWant.walk, t.colWant.walkcol = undo.wantWalk, undo.wantWalkcol
    t.colWant.modelRampCol = undo.wantRamp
    t.modelRampSolid, t.modelRampReload, t.previousRamp = undo.rampSolid, undo.rampReload, undo.previousRamp
  end
  sinceChange = stopwatch.new()
end

-- A commit taken back (the swap's terrain could not be imported, or its collision never came): the new parts out of
-- sight and collision, the old ones shown and colliding again as they were, then all that was staged dropped.
function M.swapUndo(gen)
  if not swapState or (gen ~= nil and swapState.gen ~= gen) or not swapState.committed then return false end
  local sw = swapState
  swapState = nil
  for _, p in ipairs(sw.parts) do
    local o = scenetree.findObjectById(p.id)
    if o then o:setHidden(true); o:setField('collisionType', 0, 'None') end
  end
  for t in pairs(sw.tiles) do
    if t.oldSkin then
      for _, w in ipairs(M.SKIN_WHATS) do
        local o = t.oldSkin[w] and scenetree.findObjectById(t.oldSkin[w])
        if o then o:setField('collisionType', 0, oldCollide(t, w)); o:setHidden(w == 'puddle' and not M.puddlesShown) end
      end
    end
  end
  for t, deck in pairs(sw.decks) do
    t.deck, t.exactShape.deck, t.exactOf.deck = deck.old, deck.shape, deck.of
    t.slots['x:deck'] = deck.slot
    if deck.cq then t.cq = t.cq or {}; t.cq.deck = deck.cq end
    for _, q in ipairs(deck.waiting) do walkQ[#walkQ + 1] = q end
    for id, fields in pairs(deck.objects) do
      local o = scenetree.findObjectById(id)
      if o then o:setHidden(fields[1]); o:setField('collisionType', 0, fields[2]) end
    end
  end
  swapRestore(sw)
  markDirty('swap')
  -- (the restored skins' collision, and a restored terrain's: rebuilt as a commit's, after the quiet frames;
  -- swapRolledBack says when it is in effect)
  swapBack = { reloaded = false, frames = 0 }
  return true
end

-- Puddles (the skins' "puddle" part, server roadwear.puddle_chunks): drawn only while the ground is wet (wetlook.lua
-- calls this at its step changes, never per frame); dry, every puddle object is hidden: no draw at all. A part made
-- later takes the state as it is made.
M.puddlesShown = false
M.puddleFlips = 0
-- (roadstate.lua) the object ids of geotile gkey's skin parts named in whats (its new and its old skin's: the old one
-- shows until the new one is made); {} for a tile the mod does not have.
function M.refreshPartHook()
  if not M.onSkinPart then M.partMade = M.onKeepupPart; return end
  M.partMade = function(what, tile, skin, id)
    if M.onKeepupPart then M.onKeepupPart(what, tile) end
    if skin then M.onSkinPart(tile, what, id) end
  end
end

function M.skinObjects(gkey, whats)
  local t = tiles[geoKey(gkey)]
  local out = {}
  if not t then return out end
  for _, w in ipairs(whats or M.SKIN_WHATS) do
    if t[w] then out[#out + 1] = t[w] end
    if t.oldSkin and t.oldSkin[w] then out[#out + 1] = t.oldSkin[w] end
  end
  return out
end

-- A tile's puddle objects that are drawn when the puddles are shown: over a generation swap the staged part is hidden
-- until its commit (which takes the state then), the outgoing skin's from it on (swapUndo takes the state again).
function M._puddlesOf(t)
  local staged = swapState ~= nil and swapState.tiles[t] ~= nil
  local committed = staged and swapState.committed
  return { (not staged or committed) and t.puddle or false, not committed and t.oldSkin and t.oldSkin.puddle or false }
end

function M.setPuddles(on)
  on = on and true or false
  if on == M.puddlesShown then return 0 end
  M.puddlesShown = on
  local n = 0
  for _, t in pairs(tiles) do
    for _, id in ipairs(M._puddlesOf(t)) do
      local o = id and scenetree.findObjectById(id)
      if o then o:setHidden(not on); n = n + 1 end
    end
  end
  M.puddleFlips = M.puddleFlips + 1
  return n
end

-- (aquaplane.lua) the puddle parts shown: { id = the object's id, spots = its skin's spots (flat, relative to the
-- object: server roadwear.puddle_spots) } appended to out; none while dry. A staged swap's new part (hidden) is left
-- out until its commit.
function M.puddleParts(out)
  out = out or {}
  if not M.puddlesShown then return out end
  for _, t in pairs(tiles) do
    local sp = t.skin and t.skin.puddle and t.skin.puddle.spots
    if t.puddle and type(sp) == 'table' and #sp > 0 then out[#out + 1] = { id = t.puddle, spots = sp } end
  end
  return out
end

-- Pure: does the level line from (x, y) along (dx, dy) (unit) cross box b { x0, y0, _, x1, y1 } between 0 and r m? False,
-- or where it goes in and out (m).
function M.boxAhead(b, x, y, dx, dy, r)
  local t0, t1 = 0, r
  for _, a in ipairs({ { x, dx, b[1], b[4] }, { y, dy, b[2], b[5] } }) do
    if math.abs(a[2]) < 1e-9 then
      if a[1] < a[3] or a[1] > a[4] then return false end
    else
      local p, q = (a[3] - a[1]) / a[2], (a[4] - a[1]) / a[2]
      t0, t1 = math.max(t0, math.min(p, q)), math.min(t1, math.max(p, q))
    end
  end
  if t0 > t1 then return false end
  return t0, t1
end

-- Pure: is the ground of box b, t0..t1 m ahead of a camera at height z, in a view pitched by pitch (radians, up is
-- positive)? The ground: from the box's bottom up to the camera's height at most (what is higher may be sky); the view:
-- PUDDLE_VIEW_DEG up and down, less than the usual cameras have.
M.PUDDLE_VIEW_DEG = 20
function M.groundInView(b, z, t0, t1, pitch)
  local half = math.rad(M.PUDDLE_VIEW_DEG)
  local low, top = b[3] - z, math.max(b[3], math.min(b[6], z)) - z
  local lo = math.min(math.atan2(low, t0), math.atan2(low, t1))
  local hi = math.max(math.atan2(top, t0), math.atan2(top, t1))
  return pitch - half <= hi and pitch + half >= lo
end

-- (wetlook.lua, at its checks while it warms the puddles up) is a made puddle object where a camera at p looking along
-- d draws it: its box within r m straight ahead and its ground in the view, no more than r above or below (behind: one
-- behind it too, as a level mirror shows it)?
function M.puddleAhead(p, d, r, behind)
  local n = math.sqrt(d.x * d.x + d.y * d.y)
  local pitch = math.atan2(d.z, n)
  local dx, dy = 0, 0                     -- (looking straight down: what is under it)
  if n > 0.05 then dx, dy = d.x / n, d.y / n end
  local ahead, back = false, not behind
  for _, t in pairs(tiles) do
    for _, id in ipairs(M._puddlesOf(t)) do
      local b = id and objectBox(id)
      if b and p.z - b[6] < r and b[3] - p.z < r then
        local t0, t1 = M.boxAhead(b, p.x, p.y, dx, dy, r)
        ahead = ahead or t0 and M.groundInView(b, p.z, t0, t1, pitch)
        t0, t1 = M.boxAhead(b, p.x, p.y, -dx, -dy, r)
        back = back or t0 and M.groundInView(b, p.z, t0, t1, 0)
        if ahead and back then return true end
      end
    end
  end
  return false
end

-- (probes) tiles whose skin has a puddle part, those made, and the made ones shown; one made object's id and shape
function M.puddleStats()
  local parts, made, shown, any = 0, 0, 0, nil
  for _, t in pairs(tiles) do
    if t.skin and t.skin.puddle then parts = parts + 1 end
    local o = t.puddle and scenetree.findObjectById(t.puddle)
    if o then
      made = made + 1
      if not o:isHidden() then shown = shown + 1 end
      any = any or { id = t.puddle, shape = o:getField('shapeName', 0) }
    end
  end
  return { parts = parts, made = made, shown = shown, any = any }
end

-- Is the collision of the last rollback (swapUndo) in effect: its rebuild ran, and a frame has passed? True when no
-- rollback is waiting.
function M.swapRolledBack()
  if swapBack and swapBack.reloaded and swapBack.frames >= 1 then swapBack = nil end
  return swapBack == nil
end

-- The level is ending (or the extension): whatever swap there is is forgotten, its objects are the level's to delete.
function M.swapCancel()
  swapState, swapBack = nil, nil
end

function M.swapAbort(gen)
  if not swapState or (gen ~= nil and swapState.gen ~= gen) then return false end
  if swapState.committed then return M.swapUndo(swapState.gen) end
  local sw = swapState
  swapState = nil
  swapRestore(sw)
  return true
end
M._swapState = function() return swapState end

-- A geotile's old skin objects go (all, or only part what: its new one is made).
function M.dropOldSkin(t, what)
  if not t.oldSkin then return end
  local function drop(w)
    if t.oldSkin[w] then retireFar(t.oldSkin[w]); t.oldSkin[w] = nil; M.geoStats.skinSwaps = M.geoStats.skinSwaps + 1 end
    if t.oldSkin['s:' .. w] then slotDrop(t.oldSkin['s:' .. w]); t.oldSkin['s:' .. w] = nil end
  end
  if what then drop(what) else for _, w in ipairs(M.SKIN_WHATS) do drop(w) end end
  if next(t.oldSkin) == nil then t.oldSkin = nil end
end

-- Server message `roads_exact` {anchorId, key, parts {what: path | false}, slots}: parts shown as their exact variant
-- for this anchor (false: the base shape again), each swapped once its new object is made.
function M.onExact(msg, currentAnchor)
  local t = tiles[geoKey(msg.key)]
  if not t or msg.anchorId ~= currentAnchor or type(msg.parts) ~= 'table' then
    if type(msg.slots) == 'table' then for w in pairs(msg.slots) do slotDrop(msgSlot(msg, w)) end end
    return false
  end
  for what, path in pairs(msg.parts) do
    if M.DECK_PIECE_SET[what] and (t.deckFallback or not t.parts[what]) then
      slotDrop(msgSlot(msg, what))
    elseif t.parts[what] then
      local sl = msgSlot(msg, what)
      if t.slots['x:' .. what] then t.oldPartSlot = t.oldPartSlot or {}; t.oldPartSlot[what] = t.slots['x:' .. what] end
      t.slots['x:' .. what] = sl
      if path then
        t.exactShape[what] = sl and sl.path or path
        t.exactOf[what] = msg.anchorId
        M.geoStats.exact = M.geoStats.exact + 1
      else
        t.exactShape[what], t.exactOf[what] = nil, nil
        M.geoStats.exactBase = M.geoStats.exactBase + 1
      end
      if t[what] then         -- made: the new shape made beside it, the old one deleted then (update)
        t.oldPart = t.oldPart or {}
        if t.oldPart[what] then deleteQ[#deleteQ + 1] = t.oldPart[what] end
        t.oldPart[what] = t[what]
        t[what] = nil
        if t.cq then t.cq[what] = nil end
        local keep = {}
        for _, q in ipairs(walkQ) do if not (q.tile == t and q.what == what) then keep[#keep + 1] = q end end
        walkQ = keep
        local q = { key = geoKey(msg.key), what = what, tile = t, geo = true, swap = true,
          renderOnly = geoRenderOnly(what, t) }
        walkQ[#walkQ + 1] = q
      end
    end
  end
  sinceChange = stopwatch.new()
  return true
end

-- A rebase / teleport near (core.lua): every geotile placed into anchor a (aid): its made parts moved (setPosRot),
-- its rows mapped again for their modules, its skin moved and lifted until the new anchor's comes (onSkin). Returns
-- the tiles moved.
function M.replace(a, aid)
  if not a then return 0 end
  speedtraps.resetMotion()
  anchorObj = a
  local n = 0
  for key, t in pairs(tiles) do
    if t.geo then
      t.anchor = aid
      M.placeGeoTile(t, a)
      for what, pp in pairs(t.pls) do
        local p = t.parts[what]
        local x, y, z = pp.xf:apply(p.pos[1], p.pos[2], p.pos[3])
        for _, id in ipairs({ t[what], t.oldPart and t.oldPart[what] or false }) do
          local o = id and scenetree.findObjectById(id)
          if o then o:setPosRot(x, y, z, pp.q[1], pp.q[2], pp.q[3], pp.q[4]) end
        end
      end
      -- the skin (its anchor's world): moved rigidly at its pivot into this one, lifted over the new block's quantum
      local sk = t.skin
      if sk and sk.anchorObj and sk.anchor ~= aid then
        local pv = sk.pivot
        local xf = sk.anchorObj:worldTransformTo(a, pv[1], pv[2], pv[3])
        local qx, qy, qz, qw = xf:beamngQuat()
        local lift = (sk.q or 0) / 2 + M.SKIN_LIFT_M
        for _, w in ipairs(M.SKIN_WHATS) do
          local e = sk[w]
          local o = e and t[w] and scenetree.findObjectById(t[w])
          if o then
            local x, y, z = xf:apply(e.pos[1], e.pos[2], e.pos[3])
            o:setPosRot(x, y, z + lift, qx, qy, qz, qw)
          end
        end
        for _, id in ipairs(t.objs) do deleteQ[#deleteQ + 1] = id end      -- (DecalRoads cannot turn)
        t.objs, t.queued = {}, 0
        sk.stale = true
      end
      if t.customAt then          -- its 3dmr models (onGeoTile): moved as its parts are
        local bridgePl
        for _, c in ipairs(t.customAt) do
          local o = scenetree.findObjectById(c.id)
          if o then
            if c.bridge and not bridgePl then bridgePl = partPlacement(t, a, 0) end
            local pp = c.bridge and bridgePl or (t.pls.bld or t.rowPl)
            local x, y, z = pp.xf:apply(c.pos[1], c.pos[2], c.pos[3])
            o:setPosRot(x, y, z, pp.q[1], pp.q[2], pp.q[3], pp.q[4])
          end
        end
      end
      if t.data then geoRows(key, t, t.data, true) end
      n = n + 1
    end
  end
  -- the far geotiles: their made parts moved (their lamps are trees.lua geotiles: placed by trees.transform / reanchor)
  for _, f in pairs(far) do
    if f.geo then
      f.anchor = aid
      for _, p in pairs(f.parts) do
        M._farPartPlace(f, p, a)          -- (defined below, with the far geotiles)
        local o = p.id and scenetree.findObjectById(p.id)
        if o then o:setPosRot(p.at[1], p.at[2], p.at[3], p.rot[1], p.rot[2], p.rot[3], p.rot[4]) end
      end
      M.geoStats.farReplaced = (M.geoStats.farReplaced or 0) + 1
    end
  end
  -- queued entries of the skins of other anchors go (their positions are those anchors')
  local function keep(list)
    local out = {}
    for _, q in ipairs(list) do
      if not (q.skin and q.tile and q.tile.skin and q.tile.skin.anchor ~= aid) then out[#out + 1] = q end
    end
    return out
  end
  walkQ, parked, held, createQ = keep(walkQ), keep(parked), keep(held), keep(createQ)
  if n > 0 then markDirty('anchor'); sinceChange = stopwatch.new() end
  M.geoStats.replaced = M.geoStats.replaced + n
  return n
end

-- The geotile keys whose quads in the current anchor's world come within r of (x, y).
function M.geoKeysNear(x, y, r)
  local a = anchorObj
  if not a then return {} end
  local la, lo = a:worldToGeodetic(x, y, 0)
  local kx, ky = geotile.tileOf(la, lo)
  local side = 40075016.686 * math.max(math.cos(math.rad(la)), 0.01) / 2 ^ geotile.Z
  local rings = math.ceil(r / side) + 1
  local out = {}
  for dy = -rings, rings do
    for dx = -rings, rings do
      local gx, gy = kx + dx, ky + dy
      if geotile.quadDist(geotile.quad(a, geotile.Z, gx, gy), x, y) <= r then
        out[#out + 1] = geotile.key(gx, gy)
      end
    end
  end
  return out
end

-- The geotile under (x, y) of the current anchor's world, or nil.
function M.geoKeyAt(x, y)
  local a = anchorObj
  if not a then return nil end
  local la, lo = a:worldToGeodetic(x, y, 0)
  return geotile.key(geotile.tileOf(la, lo))
end

-- Is geotile t made for anchor aid: its content's colliding parts made (busy: tile keys with meshes queued), its skin
-- this anchor's and made?
local function geoMade(t, aid, busy)
  if not t or not t.geo or busy[geoKey(t.gkey)] then return false end
  if not t.skin or t.skin.anchor ~= aid or t.skin.pending > 0 or t.queued > 0 then return false end
  return true
end
M._geoMade = geoMade

-- Server message `roads_tile` {anchorId, key, path, n, data (the file's JSON, optional), slots}. A geotile key
-- (geotile.lua): onGeoTile (a: the current anchor, geodesy).
function M.onTile(msg, currentAnchor, a)
  if not M.enabled then return false end
  switchAnchor(currentAnchor)
  if geotile.isKey(msg.key) then return M.onGeoTile(msg, currentAnchor, a) end
  if msg.anchorId ~= currentAnchor then return false end
  local key = tileKey(msg.anchorId, msg.key)
  if tiles[key] then dropTile(key) end
  -- the file's JSON in the message (server staging.inline_json: Windows' first read of a file the server just wrote took
  -- up to 0.5 s in the frame), else the file
  local ok, data = true, msg.data
  if type(data) ~= 'table' then ok, data = pcall(jsonDecode, readFile(msg.path) or '') end
  if not ok or type(data) ~= 'table' or type(data.chunks) ~= 'table' then
    lastError = 'unreadable road tile ' .. tostring(msg.path)
    return false
  end
  discardCoarsePieces(data)
  M.loadWalkMaterials(data.walk)
  -- pooled shape files: the server's slot paths instead of the tile's own files
  local slots = {}
  for _, what in ipairs(withStreamParts({ 'road', 'deck', 'walk', 'walkcol', 'bld', 'bld2', 'bld3', 'bld4', 'bldcol', 'wire', 'signs', 'tunnel', 'rail', 'rail2', 'rail3',
      'railcol', 'railcol2', 'railcol3', 'barrier', 'buscol', 'exits', 'mileposts', 'merges', 'speeds', 'dirs', 'rsigns', 'autobahn' })) do
    local sl = msgSlot(msg, what)
    if sl then
      if type(data[what]) == 'table' and type(data[what].pos) == 'table' then
        data[what] = { shape = sl.path, pos = data[what].pos }
        slots[what] = sl
      else
        slotDrop(sl)                -- nothing will load it
      end
    end
  end
  local road = type(data.road) == 'table' and data.road.shape and type(data.road.pos) == 'table' and data.road
  tiles[key] = { anchor = msg.anchorId, objs = {}, queued = road and 0 or #data.chunks,
    colliders = type(data.colliders) == 'table' and data.colliders or {}, slots = slots, at = now(), colWant = {} }
  if clifftalus.enabled then
    local parts = {}
    for _, what in ipairs(M.CLIFF_WHATS) do
      if data[what] then parts[what] = true end
    end
    if next(parts) then tiles[key].cliffParts = parts end
  end
  protectWater(tiles[key], data, a)
  if type(data.speedTraps) == 'table' and data.speedTraps[1] then
    speedtraps.onRows(key, data.speedTraps)
    tiles[key].speedTraps = true
  end
  sinceChange = stopwatch.new()
  if road then                -- the tile's road mesh replaces its DecalRoads (server/roadmesh.py)
    walkQ[#walkQ + 1] = { key = key, walk = road, what = 'road', tile = tiles[key] }
  else
    for _, c in ipairs(data.chunks) do createQ[#createQ + 1] = { key = key, chunk = c } end
  end
  if type(data.talus) == 'table' and type(data.talus.items) == 'table' then
    require('beamngEarth/trees').onRows(msg.anchorId, 't'..tostring(msg.key), data.talus.items, data.talus.groups, 17)
    tiles[key].talus = true
  end
  if type(data.props) == 'table' and type(data.props.items) == 'table' then   -- street lights, poles (trees.lua)
    if type(data.townsigns) == 'table' then   -- the town signs' faces: their Materials and shapes first (townsigns.lua)
      local townsigns, trees = require('beamngEarth/townsigns'), require('beamngEarth/trees')
      townsigns.register(trees, data.townsigns)
      townsigns.addSigns(trees, msg.anchorId, data.props.items, data.props.groups)   -- (the trees in front: hidden)
    end
    require('beamngEarth/trees').onRows(msg.anchorId, 'p' .. tostring(msg.key), data.props.items, data.props.groups)
    require('beamngEarth/nightlights').onRows(key, data.props.items, data.props.groups)   -- (the lamps' light)
    tiles[key].props = true
  end
  hedgeRows(key, tiles[key], data, msg.anchorId, msg.key)
  if type(data.guardrails) == 'table' and type(data.guardrails.items) == 'table' and #data.guardrails.items > 0 then
    require('beamngEarth/trees').onRows(msg.anchorId, 'g' .. tostring(msg.key),
      data.guardrails.items, data.guardrails.groups, 17)
    tiles[key].guardrails = true
    tiles[key].guardrailRows = #data.guardrails.items
  end
  if type(data.park) == 'table' and data.park[1] then      -- curbside parking spots (parking.lua)
    require('beamngEarth/parking').onRows(msg.anchorId, key, data.park)
    tiles[key].park = true
  end
  if type(data.fuel) == 'table' and data.fuel[1] then      -- gas stations: pumps, refuel areas (gasstations.lua)
    require('beamngEarth/gasstations').onRows(msg.anchorId, key, data.fuel)
    tiles[key].fuel = true
  end
  railparts.add(key, tiles[key], data.railRoutes)
  M.railplace.add(key, tiles[key], data.railRoutes)
  if type(data.wells) == 'table' and data.wells[1] then    -- oil wells' pump jacks (pumpjacks.lua)
    require('beamngEarth/pumpjacks').onRows(key, data.wells)
    tiles[key].wells = true
  end
  require('beamngEarth/windturbines').onRows(key, type(data.turbines) == 'table' and data.turbines or {})
  tiles[key].turbines = type(data.turbines) == 'table' and #data.turbines > 0
  if type(data.sound) == 'table' and data.sound[1] then    -- tunnels' and bridges' sound spaces (ambience.lua)
    require('beamngEarth/ambience').onSpaces(key, data.sound)
    tiles[key].sound = true
  end
  if type(data.signs) == 'table' and data.signs.shape and type(data.signs.pos) == 'table' then
    walkQ[#walkQ + 1] = { key = key, walk = data.signs, what = 'signs', renderOnly = true, tile = tiles[key] }
  end
  if type(data.wire) == 'table' and data.wire.shape and type(data.wire.pos) == 'table' then    -- pole wires
    walkQ[#walkQ + 1] = { key = key, walk = data.wire, what = 'wire', tile = tiles[key] }
  end
  -- a sign tile (key "s<tx>_<ty>"): its render-only sign shapes, kept in signData for setSignsEnabled
  tiles[key].signOnly = tostring(msg.key):match('^s%-?%d+_') ~= nil
  tiles[key].signData = {}
  if type(data.dirs_faces) == 'table' then       -- the direction boards' Materials, before their shape (dirsigns.lua)
    require('beamngEarth/dirsigns').register(data.dirs_faces)
  end
  for _, what in ipairs(M.SIGN_WHATS) do
    local sign = data[what]
    if type(sign) == 'table' and sign.shape and type(sign.pos) == 'table' then
      tiles[key].signData[what] = sign
      if M.signsEnabled then
        walkQ[#walkQ + 1] = { key = key, walk = sign, what = what, tile = tiles[key], renderOnly = true }
      end
    end
  end
  -- sidewalks, bridge decks, buildings (split in parts under the engine's 16-bit index limit), the buildings'
  -- lean collision mesh: colliders only near the car (M.COLLIDE_M); with a bldcol the drawn buildings only render
  local tx, ty = tostring(msg.key):match('^s?(%-?%d+)_(%-?%d+)$')
  tiles[key].cx = tx and (tonumber(tx) + 0.5) * M.TILE_M or nil
  tiles[key].cy = ty and (tonumber(ty) + 0.5) * M.TILE_M or nil
  -- buildings on but none in this tile (server roads.write_tile bld_none: its only one a gas station's canopy outline,
  -- left out; the user, 2026-10-29: "the third canopy is a building"): its far building tile, which has every outline,
  -- is hidden as by a building mesh
  tiles[key].bldNone = data.bldNone == true or nil
  -- a lean collision mesh ("bldcol", "walkcol", "railcol": server cdae collision_only) makes the drawn ones render-only
  -- (railcol: the track's bed and decks without its rails and sleepers, server railways.collision_mesh; mpsteppe's, from
  -- Madderose's PR #41)
  local lean = type(data.bldcol) == 'table' and data.bldcol.shape ~= nil
  local leanDeck = type(data.deckCol1) == 'table' and data.deckCol1.shape ~= nil
  local leanWalk = type(data.walkcol) == 'table' and data.walkcol.shape ~= nil
  local leanRail = hasRailCol(data, true)
  -- tunnels (server roadmesh.tunnel: tubes and portals) and railway tracks (server railways.py) collide like the decks
  for _, what in ipairs(withStreamParts({ 'walk', 'deck', 'bld', 'bld2', 'bld3', 'bld4', 'bldcol', 'walkcol', 'tunnel', 'barrier', 'rail', 'rail2', 'rail3', 'railcol', 'railcol2', 'railcol3',
      'buscol' })) do
    local w = data[what]
    if M._cliffsOn and M.isCliffStrip(what) and not require('beamngEarth/cliffcontact').ready then w = nil end
    if type(w) == 'table' and w.shape and type(w.pos) == 'table' then
      local q = { key = key, walk = w, what = what, tile = tiles[key],
        renderOnly = (M._cliffsOn and (M.isCliff(what) or M.isCliffStrip(what))) or (M._boundariesOn and M.isHedge(what)) or (lean and what:sub(1, 3) == 'bld' and what ~= 'bldcol')
          or (leanDeck and what == 'deck') or (leanWalk and what == 'walk') or (leanRail and isRailDrawn(what)) }
      if leanDeck and what == 'deck' then tiles[key].deckWalk = w end
      if not q.renderOnly then tiles[key].colWant[what] = true end
      if q.renderOnly or M.collideNear(tiles[key]) then walkQ[#walkQ + 1] = q else parked[#parked + 1] = q end
    end
  end
  return true
end

-- Server message `bldfar_tile` {anchorId, key, path, n}: a far tile's buildings (render-only, the lite mesh);
-- shown only while the road tile of the same square has no building mesh of its own (nor says it has none:
-- bldNone). `bldsky_tile` the same for a skyline tile (server buildings.skyline_tile: SKY_UNIT x SKY_UNIT road
-- tiles, key "ux_uy"), shown only while not all of its squares' far tiles are here (they come as whole groups: no
-- hole while they arrive, none left over after).
M.SKY_UNIT = 4
-- `brfar_tile` (kind 'B'): a far bridge tile's decks (server buildings.far_bridge_tile), shown only while the road
-- tile of the same square has no deck or road mesh of its own.
function M.onFarTile(msg, currentAnchor, kind)
  if kind == true then kind = 'S' end
  local sky = kind == 'S'
  if not M.enabled then return false end
  if geotile.isKey(msg.key) then return M.onFarGeo(msg, currentAnchor, kind) end
  switchAnchor(currentAnchor)
  if msg.anchorId ~= currentAnchor then return false end
  local ok, data = true, msg.data              -- (in the message, else the file: as onTile)
  if type(data) ~= 'table' then ok, data = pcall(jsonDecode, readFile(msg.path) or '') end
  if not ok or type(data) ~= 'table' then lastError = 'unreadable far building tile ' .. tostring(msg.path); return false end
  local key = tileKey(msg.anchorId, (kind or '') .. msg.key)
  if not kind then farSeen[key] = true end
  local old = far[key]
  if old then farLamps(key, old, false) end
  if old and old.id then retireFar(old.id) end
  if old then slotDrop(old.slot) end
  far[key] = nil
  local sl = msgSlot(msg, 'shape')
  if data.shape and type(data.pos) == 'table' then
    local ux, uy = nil, nil
    if sky then ux, uy = string.match(tostring(msg.key), '^(-?%d+)_(-?%d+)$') end
    far[key] = { anchor = msg.anchorId, shape = sl and sl.path or data.shape, pos = data.pos, slot = sl,
                 sky = sky and { tonumber(ux), tonumber(uy) } or nil,
                 deckOf = kind == 'B' and tileKey(msg.anchorId, msg.key) or nil,
                 lamps = type(data.lamps) == 'table' and #data.lamps > 0 and data.lamps or nil }
    farQ[#farQ + 1] = key
  else
    slotDrop(sl)
  end
  return true
end

-- Server message `bldfar_drop` {anchorId, key} (`bldsky_drop` with sky).
function M.onFarDrop(msg, kind)
  if kind == true then kind = 'S' end
  if geotile.isKey(msg.key) then
    local key = M.farGeoKey(kind or 'F', msg.key)
    local f = far[key]
    if f and f.geo and (f.kind == 'F' or f.kind == 'P' or f.kind == 'S') and M.dropWaits(f) then
      f.dropWait = f.dropWait or now()   -- (no coarser LOD made to take over yet: it stays until one is, updateFarGeo)
      M._markFarOf(f)
      return true
    end
    return M.dropFarGeo(key)
  end
  local key = tileKey(msg.anchorId, (kind or '') .. msg.key)
  if not kind then farSeen[key] = nil end
  local f = far[key]
  if f and f.ghost then return end
  if f then farLamps(key, f, false) end
  if f and f.id then retireFar(f.id) end
  if f then slotDrop(f.slot) end
  far[key] = nil
end

-- A far tile is hidden while its square's road tile shows buildings (they are the same, colliding).
-- Pure: are all the far tiles of skyline square (ux, uy) of anchor aid here (seen: key -> true)?
function M.skyCovered(seen, aid, ux, uy)
  local n = M.SKY_UNIT
  for i = 0, n - 1 do
    for j = 0, n - 1 do
      if not seen[tileKey(aid, (ux * n + i) .. '_' .. (uy * n + j))] then return false end
    end
  end
  return true
end

-- Road geotiles (M.geo): a far tile's 256 m square (key "a:[B]tx_ty") is the road tiles' when every geotile within its
-- reach has its content here (buildings made, or none; decks: its deck made or none, and its skin's road mesh), the
-- keys found once per far tile (its anchor's world). With anchor far tiles (a server without hello.farGeo) a square at
-- the road tiles' edge shows its far buildings over the geotiles it overlaps; far geotiles (below) have no such seam.
local function geoSquareCovered(f, sq, deck)
  if not f.geoKeys then
    local tx, ty = tostring(sq):match('(%-?%d+)_(%-?%d+)$')
    if not tx or not anchorObj then return false end
    f.geoKeys = M.geoKeysNear((tonumber(tx) + 0.5) * M.TILE_M, (tonumber(ty) + 0.5) * M.TILE_M, M.TILE_M * 0.5)
  end
  if #f.geoKeys == 0 then return false end
  for _, k in ipairs(f.geoKeys) do
    local t = tiles[geoKey(k)]
    if not t then return false end
    if deck then
      if (t.parts.deck and not t.deck) or not t.road then return false end
    elseif t.parts.bld and not t.bld then
      return false
    end
  end
  return true
end

-- Far geotiles (server hello.farGeo == M.FAR_GEO: blockworker.far_geo; .claude/work/geotiles_plan.md phase 2): the far
-- buildings (kind 'F', key 'g17_x_y': the road geotiles' own grid), the skyline ('S', 'g15_x_y': 4 x 4 of them) and
-- the far bridges ('B', 'g15_x_y': a piece per road geotile under it), each made once in its tile's frame and kept
-- across rebases and teleports near: M.replace places its parts rigidly at their pivots into the new anchor (render-
-- only, nothing made again). One ownership rule by geotile key: a far buildings tile holds the very buildings the road
-- geotile of its key holds and hides once that one's are made; a far bridge piece hides once its road geotile's deck
-- and road mesh are made; a skyline tile while all 16 far buildings tiles of its square are here. Their street lamps
-- are trees.lua geotiles (one per road geotile key, placed and moved with the trees'), shown while their tile shows.
M.FAR_GEO = 1
-- Far building packs (hello.farPack, server buildings.PACK_*): past the road geotiles' own far tiles the far buildings
-- of a whole skyline square (geotile.Z - 2) come as one shape, kind 'P' (a third of a town's shape files were far
-- buildings tiles, 2026-11-13). A pack shows until its square's 16 far tiles are all here and made (or waiting hidden);
-- a far tile dropped while its square's pack is not made yet stays until it is (PACK_HANDOVER_S at most), and a
-- skyline square hides under its shown pack.
M.FAR_PACK = 1
M.PACK_HANDOVER_S = 15
-- The horizon ring (hello.farHz, server bldhz.py): past the skyline the tall buildings of a zoom-12 geotile, kind 'H',
-- a piece per skyline square (its sub key, geotile.Z - 2). A piece hides while its square has its skyline tile (made, or
-- one with nothing in it), its pack made, or all its far buildings tiles in and made (M.hzCovered): never drawn twice.
M.FAR_HZ = 1
function M.debugFar() return far end       -- (tests)
M.farGeo = false
function M.setFarGeo(on) M.farGeo = on and true or false end
local function farGeoKey(kind, gkey) return tostring(kind) .. ':' .. tostring(gkey) end
M.farGeoKey = farGeoKey
M.FAR_GEO_ORPHAN_S = 120    -- a far geotile of an old server session not sent again goes after this long

-- Event-driven LOD checks (the user, 2026-11-21: "lower LODs stick around too long ... Often you can see 2 LODs
-- overlap"). The round-robin below visits FAR_CHECKS_PER_FRAME far entries a frame: with ~2,800 of them after a long
-- drive a pack stayed drawn over its square's far tiles for up to ~35 frames after they were all made, and a skyline
-- over its pack. Any change that can flip a square's LOD (a far part made or dropped, a near building made or deleted)
-- marks every LOD of that square; flushFar checks them in the same frame, coarse kinds first (a far tile hides under
-- its pack's stored state). Nothing marked: nothing done.
local farDirty, farDirtyAny = {}, false
local function markFar(key)
  if far[key] then farDirty[key] = true; farDirtyAny = true end
end
-- Skyline square (a geotile key at geotile.Z - 2) of road geotile gkey, or nil.
local function squareOf(gkey)
  local z, x, y = geotile.parse(gkey)
  if not z then return nil end
  return geotile.key(math.floor(x / M.SKY_UNIT), math.floor(y / M.SKY_UNIT), z - 2)
end
M._squareOf = squareOf
-- Every far LOD of skyline square sq: its pack, skyline, horizon tile, far bridge tile and 16 far buildings tiles.
local function markSquare(sq)
  local z, x, y = geotile.parse(sq)
  if not z then return end
  markFar(farGeoKey('P', sq)); markFar(farGeoKey('S', sq)); markFar(farGeoKey('B', sq))
  markFar(farGeoKey('H', geotile.key(math.floor(x / 8), math.floor(y / 8), z - 3)))
  local n = 2 ^ (geotile.Z - z)
  for j = 0, n - 1 do
    for i = 0, n - 1 do markFar(farGeoKey('F', geotile.key(x * n + i, y * n + j, geotile.Z))) end
  end
end
M._markSquare = markSquare
function M._markBridge(gkey) markFar(farGeoKey('B', squareOf(gkey) or '')) end
-- The squares a far geotile f's LODs stand for (its own; a horizon tile's: one a piece).
local function markFarOf(f)
  if not f or not f.geo then return end
  if f.kind == 'F' then markSquare(squareOf(f.gkey) or '')
  elseif f.kind == 'H' then for sq in pairs(f.parts) do markSquare(sq) end
  else markSquare(f.gkey) end
end
M._markFarOf = markFarOf

-- A far geotile part's placement into anchor a: its position (p.at) and rotation (p.rot), rigid at its pivot.
local function farPartPlace(f, p, a)
  local pl = geotile.placement(f.frame, a, 0, 0, p.pivot or 0)
  local xf = geodesy.transformOf(pl.r, pl.t)
  local qx, qy, qz, qw = xf:beamngQuat()
  local x, y, z = xf:apply(p.pos[1], p.pos[2], p.pos[3])
  p.at, p.rot = { x, y, z }, { qx, qy, qz, qw }
end
M._farPartPlace = farPartPlace

-- Pure: a far geotile's lamps {key: {pivot, rows {{x, y, z}, ...}}} as {key: {pivot, flat {x, y, z, i, ...}}} (nil: none):
-- one table a road geotile key instead of one a lamp (78k lamp tables in the 1,400 far tiles of LA, the most of the
-- mod's live Lua tables, which every collection goes through, 2026-11-02); i: the lamp's index in its rows (its phase)
function M.flatLamps(lamps)
  local out = nil
  for k17, g in pairs(type(lamps) == 'table' and lamps or {}) do
    local flat, n = {}, 0
    for i, pt in ipairs(type(g) == 'table' and type(g.rows) == 'table' and g.rows or {}) do
      local x, y, z = type(pt) == 'table' and tonumber(pt[1]), type(pt) == 'table' and tonumber(pt[2]),
        type(pt) == 'table' and tonumber(pt[3])
      if x and y and z then
        flat[n + 1], flat[n + 2], flat[n + 3], flat[n + 4] = x, y, z, i
        n = n + 4
      end
    end
    if n > 0 then
      out = out or {}
      out[k17] = { pivot = g.pivot, flat = flat }
    end
  end
  return out
end

-- A far geotile's lamps on / off: each road geotile key's rows a trees.lua geotile 'FL<kind><key>' (lampglow).
local function farGeoLamps(f, on)
  on = on and f.lamps ~= nil and anchorObj ~= nil
  if on == (f.lampOn == true) then return end
  local ok, trees = pcall(require, 'beamngEarth/trees')
  if not ok then return end
  f.lampOn = on or nil
  for k17, g in pairs(f.lamps or {}) do
    local tk = 'FL' .. f.kind .. tostring(k17)
    if on then
      local rows, flat = {}, g.flat
      for j = 1, #flat, 4 do
        local i = flat[j + 3]
        rows[#rows + 1] = { 0, flat[j], flat[j + 1], flat[j + 2], 0, 1, 1, ((i * 7919) % 997) / 997 * 0.19 }
      end
      local fr = geotile.frameOf(k17)
      if #rows > 0 and fr then
        trees.onGeoRows(tk, k17, rows, M.FAR_LAMP_GROUPS, nil, fr, tonumber(g.pivot) or 0, anchorObj)
      end
    else
      trees.dropKey('g:' .. tk)
    end
  end
end

-- A far geotile goes (its objects, slots and lamps).
function M.dropFarGeo(key)
  local f = far[key]
  if not f or not f.geo then return false end
  farGeoLamps(f, false)
  for _, p in pairs(f.parts) do
    if p.id then retireFar(p.id) end
    slotDrop(p.slot)
  end
  if f.kind == 'F' then farSeen[key] = nil end
  far[key] = nil
  markFarOf(f)              -- (a coarser LOD of its square may show again: this frame, flushFar)
  return true
end

-- Server messages `bldfar_tile` / `bldsky_tile` / `brfar_tile` with a geotile key (kind nil / 'S' / 'B'): {key, frame,
-- path / data {shape, pos, pivot, lamps {key: {pivot, rows}}; brfar: parts {key: {shape, pos, pivot}}, h}, slots}.
-- The same content again (h: a server restart, a tile dropped and wanted again) keeps its objects.
function M.onFarGeo(msg, currentAnchor, kind)
  local k = kind or 'F'
  local function release(keep)
    if type(msg.slots) == 'table' then
      for w in pairs(msg.slots) do if not (keep and keep[w]) then slotDrop(msgSlot(msg, w)) end end
    end
  end
  local ok, data = true, msg.data
  if type(data) ~= 'table' then ok, data = pcall(jsonDecode, readFile(msg.path) or '') end
  if not ok or type(data) ~= 'table' then
    release()
    lastError = 'unreadable far geotile ' .. tostring(msg.path)
    return false
  end
  local key = farGeoKey(k, msg.key)
  if k == 'F' then farSeen[key] = true end
  local old = far[key]
  local h = data.h
  if old and old.geo and h ~= nil and old.h == h and not filesGone(old.parts) then
    release()
    old.orphan, old.anchor, old.dropWait = nil, currentAnchor, nil
    M.geoStats.farKept = (M.geoStats.farKept or 0) + 1
    return true
  end
  if old then
    if old.geo then M.dropFarGeo(key) else far[key] = nil end
    if k == 'F' then farSeen[key] = true end
  end
  local frame = geotile.frameOf({ frame = msg.frame or data.frame, key = msg.key })
  if not frame then release(); lastError = 'far geotile without a frame: ' .. tostring(msg.key); return false end
  local f = { geo = true, kind = k, key = key, gkey = msg.key, frame = frame, h = h, anchor = currentAnchor, parts = {},
    lamps = M.flatLamps(data.lamps) }
  if k == 'S' or k == 'P' then
    local z, x, y = geotile.parse(msg.key)
    f.sky = { z, x, y }
  end
  local list = {}
  if k == 'B' or k == 'H' then
    for sub, e in pairs(type(data.parts) == 'table' and data.parts or {}) do list[#list + 1] = { sub, e } end
    table.sort(list, function(a, b) return tostring(a[1]) < tostring(b[1]) end)
  elseif type(data.shape) == 'string' then
    list[1] = { 'shape', { shape = data.shape, pos = data.pos, pivot = data.pivot } }
  end
  local used = {}
  for _, it in ipairs(list) do
    local sub, e = it[1], it[2]
    if type(e) == 'table' and type(e.shape) == 'string' and type(e.pos) == 'table' then
      local sl = msgSlot(msg, sub)
      used[sub] = true
      -- (near: the road geotile whose own content shows these buildings / this deck)
      local p = { shape = sl and sl.path or e.shape, slot = sl, pos = e.pos, pivot = tonumber(e.pivot) or 0,
        near = (k == 'B' and sub) or (k == 'F' and msg.key) or nil,
        ownerKey = k == 'H' and (key .. '#' .. sub) or key }
      if anchorObj then farPartPlace(f, p, anchorObj) end
      f.parts[sub] = p
      farQ[#farQ + 1] = key .. '#' .. sub
    end
  end
  release(used)
  far[key] = f
  -- (one with nothing to make is done at once: its square may hand over now; one with parts changes nothing until
  -- they are made, updateFar)
  if next(f.parts) == nil then markFarOf(f) end
  M.geoStats.far = (M.geoStats.far or 0) + 1
  return true
end

-- Is road geotile gkey showing its own buildings (every building mesh of its content made; none: it has none)?
-- (tk: its key in tiles, 'g:' .. gkey, when the caller has it: the far geotiles ask every frame)
local BLD_WHATS = { 'bld', 'bld2', 'bld3', 'bld4' }
function M.nearShowsBuildings(gkey, tk)
  local t = tiles[tk or geoKey(gkey)]
  if not t or not t.geo then return false end
  for _, what in ipairs(BLD_WHATS) do
    if t.parts[what] and not t[what] then return false end
  end
  return true
end

-- ... its own deck (made, or none) and road surface (its skin's road mesh made, or a skin without one)?
function M.nearShowsDeck(gkey, tk)
  local t = tiles[tk or geoKey(gkey)]
  if not t or not t.geo then return false end
  if t.parts.deck and not t.deck then return false end
  if t.road then return true end
  return t.skin ~= nil and t.skin.road == nil and (t.skin.pending or 0) <= 0
end

-- Does far geotile f's drop wait (M.onFarDrop, at most PACK_HANDOVER_S)? While nothing coarser is made to show
-- instead (made: every part, or none to make) and f is drawn within its reach of the car (DROP_WAIT_M; 2x for a pack,
-- 4x for a skyline: not for a teleport's far-away leftovers): a far buildings tile waits for its square's pack or
-- skyline, a pack for the skyline or the horizon piece, a skyline for the horizon piece. Leaving a town at speed the far
-- tiles 1.2 km behind went before their square's pack came (its service time, p95 20 s in a live drive), and a pack
-- before the skyline (made only once it would show, LAZY_FAR_PARTS): a hole until the coarser one was made. A coarser
-- LOD does not wait to be made under one waiting to go (farGeoHidden nearOnly).
M.DROP_WAIT_M = 4000
local DROP_REACH = { F = 1, P = 2, S = 4 }
local function lodMade(key)
  local c = far[key]
  if not c then return false end
  for _, q in pairs(c.parts) do if not q.id and not q.failed then return false end end
  return true
end
-- the horizon piece of square sq made (or its horizon tile here without one: no towers there)
local function hzMade(sq)
  local z, x, y = geotile.parse(sq)
  if not z then return false end
  local h = far[farGeoKey('H', geotile.key(math.floor(x / 8), math.floor(y / 8), z - 3))]
  if not h then return false end
  local q = h.parts[sq]
  return q == nil or q.id ~= nil or q.failed == true
end
function M.dropWaits(f)
  local sq = f.kind == 'F' and squareOf(f.gkey) or f.gkey
  if not sq or not DROP_REACH[f.kind] then return false end
  if f.kind == 'F' and (lodMade(farGeoKey('P', sq)) or lodMade(farGeoKey('S', sq))) then return false end
  if f.kind == 'P' and (lodMade(farGeoKey('S', sq)) or hzMade(sq)) then return false end
  if f.kind == 'S' and hzMade(sq) then return false end
  local p = f.parts.shape
  if not p or not p.id or p.hidden then return false end     -- (nothing drawn: nothing to keep)
  return p.at == nil or M.nearPlayer({ x = p.at[1], y = p.at[2] }, M.DROP_WAIT_M * DROP_REACH[f.kind])
end

-- A far geotile part with nothing (more) to draw for now: made, waiting hidden (LAZY_FAR_PARTS: its road geotile shows
-- its own) or failed to make (counted as done: a broken shape must not keep its square's coarser LOD forever).
local function partDone(q) return q.id ~= nil or q.deferred ~= nil or q.failed == true end
-- The 16 far buildings tiles' keys (and road geotile keys) of skyline square sq, kept on holder.
local function squareKeys(holder, sq)
  if not holder.sqKeys then
    local z, x, y = geotile.parse(sq)
    if not z then return nil end
    local n = 2 ^ (geotile.Z - z)
    holder.sqKeys, holder.sqGeo = {}, {}
    for j = 0, n - 1 do
      for i = 0, n - 1 do
        local g = geotile.key(x * n + i, y * n + j, geotile.Z)
        holder.sqKeys[#holder.sqKeys + 1], holder.sqGeo[#holder.sqGeo + 1] = farGeoKey('F', g), g
      end
    end
  end
  return holder.sqKeys, holder.sqGeo
end
-- Does square sq show its buildings at the far tiles' level (or finer): every one of its 16 far buildings tiles here and
-- made (or done), not waiting to go, or its road geotile showing its own buildings? The one hand-over rule of the pack,
-- the skyline and the horizon pieces: a coarser LOD hides in the frame this turns true, and the far tiles (hidden
-- under it while it shows: M.coarserShown) show in that same frame. Never both, never neither.
-- (a geotile whose road tile shows its own buildings counts as covered without its far tile: after a fast run the
-- far field took 30-60 s to catch up, and one far tile of sixteen missing kept the whole square's pack - walls with
-- painted windows - over the real buildings beside a stopped car; the user's report, 2026-11-14)
function M.squareFilled(holder, sq)
  local keys, geos = squareKeys(holder, sq)
  if not keys then return false end
  for idx, k in ipairs(keys) do
    local ff = far[k]
    local ok = ff ~= nil and not ff.dropWait
    if ok then
      for _, p in pairs(ff.parts) do if not partDone(p) then ok = false; break end end
    end
    if not ok and not M.nearShowsBuildings(geos[idx]) then return false end
  end
  return #keys > 0
end
-- Pack f's square: are its far tiles all here and made (or waiting hidden: their road geotile shows its own)?
function M.packCovered(f) return M.squareFilled(f, f.gkey) end

-- Horizon piece p (skyline square sq, a geotile key at geotile.Z - 2): does its square show buildings of its own (its
-- skyline tile made or empty, its pack made, or its far buildings tiles all made)?
local function partsMade(f)
  for _, q in pairs(f.parts) do if not q.id then return false end end
  return true
end
function M.hzCovered(p, sq, nearOnly)
  local s = far[farGeoKey('S', sq)]
  if s and not (nearOnly and s.dropWait) and partsMade(s) and not M.farGeoHidden(s) then return true end   -- (a skyline tile shown, not one handing over)
  local pk = far[farGeoKey('P', sq)]
  if pk and not (nearOnly and pk.dropWait) and next(pk.parts) and partsMade(pk) then return true end
  -- (all of its far tiles arrived and made: one of sixteen hid the whole piece, the towers of the other fifteen gone
  -- until theirs came, Codex review 2026-11-14; or the geotile's road tile shows its own buildings)
  return M.squareFilled(p, sq)
end

-- Is a coarser LOD of far buildings tile f's square drawn now (its pack, skyline or horizon piece made and shown)?
-- Then f stays hidden: the square's far tiles come one by one over seconds at speed, and each one drawn on top of
-- the pack's copy of the same buildings was the "lod texture" z-fighting the user saw (2026-11-21). They show
-- together once the coarser one hides (M.squareFilled). (Its stored state: flushFar checks coarse kinds first.)
local function shownPart(key, sub)
  local c = far[key]
  local q = c and c.parts[sub or 'shape']
  return q ~= nil and q.id ~= nil and not q.hidden
end
function M.coarserShown(f)
  if not f.coarse then
    local sq = squareOf(f.gkey)
    local z, x, y = geotile.parse(sq or '')
    if not z then return false end
    f.coarse = { farGeoKey('P', sq), farGeoKey('S', sq),
      farGeoKey('H', geotile.key(math.floor(x / 8), math.floor(y / 8), z - 3)), sq }
  end
  local c = f.coarse
  return shownPart(c[1]) or shownPart(c[2]) or shownPart(c[3], c[4])
end

-- Pure-ish: is far geotile f's part sub hidden now (the ownership rule above)? nearOnly: whether it waits to be made
-- (LAZY_FAR_PARTS): the rule without a coarser LOD over it (a far buildings tile under its pack is made, hidden, to
-- be ready for the hand-over) and without near shapes that are only on their way out (M._nearOwns: the far tile is
-- made, hidden, while a dropped road geotile's buildings wait for it, retireNear).
function M.farGeoHidden(f, sub, nearOnly)
  if f.kind ~= 'B' and not nearOnly then
    local part = f.parts[f.kind == 'H' and sub or 'shape']
    if M._nearOwns(part and part.ownerKey or f.key, part) then return true end
  end
  if f.kind == 'P' then return M.packCovered(f) end
  if f.kind == 'H' then
    local p = f.parts[sub]
    return p ~= nil and M.hzCovered(p, sub, nearOnly)
  end
  if f.kind == 'S' then
    local pk = far[farGeoKey('P', f.gkey)]        -- (under its square's shown pack: one waiting to go, not to be made)
    local pp = pk and pk.parts.shape
    if pp and pp.id and not pp.hidden and not (nearOnly and pk.dropWait) then return true end
    -- (its far tiles all made, not only arrived: hidden at "all seen" left the square empty while they were made; a
    -- geotile whose road tile shows its own buildings counts: the pack hands over to such a mix of near and far tiles,
    -- packCovered, and the skyline came back over the near buildings; Codex review)
    return M.squareFilled(f, f.gkey)
  end
  local p = f.parts[sub]
  if not p or not p.near then return false end
  p.nearKey = p.nearKey or geoKey(p.near)
  if f.kind == 'B' then return M.nearShowsDeck(p.near, p.nearKey) end
  if M.nearShowsBuildings(p.near, p.nearKey) then return true end
  return not nearOnly and M.coarserShown(f)
end

-- LAZY_FAR_PARTS: does far part sub of f wait (not made)? Only while it would be hidden now: a road geotile still
-- being made keeps its far buildings as the quick stand-in (the user, 2026-10-25: "load simpler versions first then
-- higher detail version later"). (LAZY_WAIT_MAX_S: a part waiting this long is made anyway, shown or hidden by the rule.)
-- A far buildings tile under its square's coarser LOD does not wait: it is made hidden, so the square can hand over.
M.LAZY_WAIT_MAX_S = 20
function M.farGeoWaits(f, sub) return M.farGeoHidden(f, sub, true) end


-- Track the lifetime of drawn near shapes. A tile may have four building meshes
-- and an old exact variant waiting in deleteQ. Only their actual deletion releases
-- ownership. Pack and skyline files each contain one indivisible shape per square.
do
  local owners, counts = {}, {}
  local frame = 0
  local releases, relHead, relTail = {}, 1, 0     -- { frame, owners } of deleted near shapes: checked again once released
  local markOwners
  function M._lodFrame()
    frame = frame + 1
    while releases[relHead] and releases[relHead][1] <= frame do
      markOwners(releases[relHead][2])
      releases[relHead] = nil
      relHead = relHead + 1
    end
  end
  function M._resetBuildings() owners, counts, releases, relHead, relTail = {}, {}, {}, 1, 0 end

  local function change(key, sub, delta, now)
    local claim = sub and key .. '#' .. sub or key
    local n = (counts[claim] or 0) + delta
    counts[claim] = n > 0 and n or nil
    local f = far[key]
    local p = f and (f.geo and f.parts[sub or 'shape'] or not f.geo and f)
    if not p then return end
    if n > 0 and p.id and not p.hidden then
      local o = scenetree.findObjectById(p.id)
      if o then o:setHidden(true) end
      p.hidden = true
    elseif n == 0 then
      p.releaseFrame = (not now) and frame + 3 or nil
    end
  end

  -- (the square's other LODs: a far tile beside the new near building shows the frame the pack hides, flushFar)
  markOwners = function(o)
    if o.square then markSquare(o.square) else markFar(o.cell); markFar(o.sky) end
  end

  local function changeOwners(o, delta, now)
    change(o.cell, nil, delta, now)
    change(o.sky, nil, delta, now)
    if o.pack then
      change(o.pack, nil, delta, now)
      change(o.horizon, o.square, delta, now)
    end
  end

  function M._buildingMade(id, t, key)
    if not t.lodOwners then
      if t.geo then
        local z, x, y = geotile.parse(t.gkey)
        local square = geotile.key(math.floor(x / 4), math.floor(y / 4), z - 2)
        t.lodOwners = { cell = farGeoKey('F', t.gkey), sky = farGeoKey('S', square),
          pack = farGeoKey('P', square), square = square,
          horizon = farGeoKey('H', geotile.key(math.floor(x / 32), math.floor(y / 32), z - 5)) }
      else
        local x, y = key:match(':(%-?%d+)_(%-?%d+)$')
        if not x then return end
        local n = M.SKY_UNIT
        t.lodOwners = { cell = key, sky = tileKey(t.anchor, 'S' .. math.floor(x / n) .. '_' .. math.floor(y / n)) }
      end
    end
    owners[id] = t.lodOwners
    changeOwners(t.lodOwners, 1)
    markOwners(t.lodOwners)
  end

  -- now: the far LOD takes over this frame (stepRetiring: it is made), no release hysteresis
  function M._buildingGone(id, now)
    local o = owners[id]
    if o then
      changeOwners(o, -1, now)
      markOwners(o)
      if not now then
        relTail = relTail + 1
        releases[relTail] = { frame + 3, o }   -- (the far LODs back after the release hysteresis, not ~35 frames)
      end
      owners[id] = nil
    end
  end
  function M._owns(id) return owners[id] ~= nil end

  function M._nearOwns(key, p)
    return counts[key] ~= nil or (p and p.releaseFrame and frame < p.releaseFrame) or false
  end
end

-- The dropped road geotiles' building shapes (retireNear): each goes once its cell's far LOD is ready to show (its far
-- tile made, hidden under them until now; or, without one, its square's pack or skyline made), the tile's new content
-- shows its buildings, or after RETIRE_MAX_S; then hidden and released at once, flushFar showing the far LOD in this
-- same frame. (Nothing a frame when none wait.)
local function retireReady(e)
  if now() - e.at > M.RETIRE_MAX_S * 1000 or M.nearShowsBuildings(e.gkey) then return true end
  local f = far[farGeoKey('F', e.gkey)]
  if f then
    for _, q in pairs(f.parts) do if not q.id and not q.failed then return false end end
    return true
  end
  local sq = squareOf(e.gkey)
  return sq ~= nil and (lodMade(farGeoKey('P', sq)) or lodMade(farGeoKey('S', sq)))
end
function M.stepRetiring()
  if #retiring == 0 then return end
  local keep = {}
  for _, e in ipairs(retiring) do
    if retireReady(e) then
      for _, id in ipairs(e.ids) do
        local o = scenetree.findObjectById(id)
        if o then o:setHidden(true) end
        deleteQ[#deleteQ + 1] = id
        M._buildingGone(id, true)
      end
    else
      keep[#keep + 1] = e
    end
  end
  retiring = keep
end
function M.retiringCount() return #retiring end     -- (tests)
local function dropRetiring()
  for _, e in ipairs(retiring) do for _, id in ipairs(e.ids) do deleteQ[#deleteQ + 1] = id end end
  retiring = {}
end
M._dropRetiring = dropRetiring

local function updateFarGeo(key, f)
  if f.dropWait then       -- (a far geotile whose drop waits for a coarser LOD to take over: M.onFarDrop)
    if not M.dropWaits(f) or now() - f.dropWait >= M.PACK_HANDOVER_S * 1000 then M.dropFarGeo(key); return end
  end
  local shown, flipped = false, false
  for sub, p in pairs(f.parts) do
    local waits = p.deferred and not p.id and M.farGeoWaits(f, sub)
    if not p.id and p.deferred and (not waits or now() - p.deferred > M.LAZY_WAIT_MAX_S * 1000) then
      p.deferred = nil          -- (LAZY_FAR_PARTS: it would show now; made next, ahead of the other far parts)
      p.waitedOut = waits or nil      -- (waited too long for its road geotile: made, shown or hidden by the rule)
      table.insert(farQ, 1, key .. '#' .. sub)
    end
    if p.id then
      local hide = M.farGeoHidden(f, sub)
      if hide ~= (p.hidden or false) then
        local o = scenetree.findObjectById(p.id)
        if o then o:setHidden(hide) end
        p.hidden = hide
        flipped = true
      end
      if not hide then shown = true end
    end
  end
  if flipped then markFarOf(f) end      -- (the square's other LODs follow this frame, or the next from flushFar)
  if f.lamps then farGeoLamps(f, shown) end
end

-- The far tiles' hide checks, round-robin: at most FAR_CHECKS_PER_FRAME a frame (all ~600 of them every frame cost
-- ~0.85 ms of every frame while driving, 2026-10-29; a far building shown or hidden a few frames later is not seen)
M.FAR_CHECKS_PER_FRAME = 80
-- A far geotile's part (far buildings, skyline, far bridge piece) that would be hidden the moment it is made (its
-- road geotile already shows its own buildings / deck, every far buildings tile under a skyline square came) is not
-- made until it would show (2026-11-13: each a shape file of its own, ~5 ms and a first draw, for an object never seen
-- while the car stays in town)
M.LAZY_FAR_PARTS = true
local farCursor = nil
local function updateFarOne(key, f)
    if f.geo then
      updateFarGeo(key, f)
    elseif f.id then
      local hide
      if f.sky then
        hide = M.skyCovered(farSeen, f.anchor, f.sky[1], f.sky[2])
      elseif f.deckOf and M.geo then      -- (a ghost: as it was, its square is another anchor's)
        hide = f.ghost and (f.hidden or false) or geoSquareCovered(f, f.deckOf, true)
      elseif f.deckOf then
        local t = tiles[f.deckOf]
        hide = t ~= nil and (t.deck ~= nil or t.road ~= nil)
      elseif M.geo then
        hide = f.ghost and (f.hidden or false) or geoSquareCovered(f, key, false)
      else
        hide = tiles[key] ~= nil and (tiles[key].bld ~= nil or tiles[key].bldNone == true)
      end
      hide = hide or M._nearOwns(key, f)
      if hide ~= (f.hidden or false) then
        local o = scenetree.findObjectById(f.id)
        if o then o:setHidden(hide) end
        f.hidden = hide
      end
    end
    if f.lamps and not f.geo then farLamps(key, f, f.id ~= nil and not f.hidden) end
end
-- The far entries marked since the last flush (markFar), coarse kinds first: a pack's state is set before the skyline
-- and the far tiles that read it, a skyline's before the horizon pieces. A drop or a re-mark while flushing waits for
-- the next frame. (Called at the end of every roads update; cheap when nothing is marked.)
local FLUSH_RANK = { P = 1, S = 2, H = 3, F = 4, B = 5 }
local function flushRank(key)
  local f = far[key]
  return f and f.geo and FLUSH_RANK[f.kind] or 6
end
function M.flushFar()
  if not farDirtyAny then return 0 end
  local list = {}
  for k in pairs(farDirty) do list[#list + 1] = k end
  farDirty, farDirtyAny = {}, false
  table.sort(list, function(a, b)
    local ra, rb = flushRank(a), flushRank(b)
    if ra ~= rb then return ra < rb end
    return a < b
  end)
  local n = 0
  for _, k in ipairs(list) do
    local f = far[k]
    if f then updateFarOne(k, f); n = n + 1 end
  end
  M.farFlushed = (M.farFlushed or 0) + n
  return n
end
local function updateFar(gov)
  if farCursor ~= nil and far[farCursor] == nil then farCursor = nil end     -- (gone: next() cannot go on from it)
  local key, f = next(far, farCursor)
  local wrapped = farCursor == nil
  for _ = 1, M.FAR_CHECKS_PER_FRAME do
    if key == nil then
      farCursor = nil
      if wrapped then break end
      wrapped = true
      key, f = next(far)
      if key == nil then break end
    end
    updateFarOne(key, f)
    farCursor = key
    key, f = next(far, key)
  end
  while #farQ > 0 and #walkQ == 0 and gov:try(farKind(), 'mid') do
    local key = table.remove(farQ, 1)
    local gk, sub = key:match('^(.-)#(.*)$')
    local f = far[gk or key]
    local p = f and f.geo and sub and f.parts[sub]
    if p and not p.id and anchorObj and M.LAZY_FAR_PARTS and not p.waitedOut and M.farGeoWaits(f, sub) then
      p.deferred = p.deferred or now()  -- (hidden the moment it would be made: made once it would show, updateFarGeo)
      M.geoStats.farDeferred = (M.geoStats.farDeferred or 0) + 1
    elseif p and not p.id and anchorObj then        -- (a far geotile's part: placed as its tile is now)
      local t0 = now()
      loadMaterials()
      farPartPlace(f, p, anchorObj)
      local ok, id = pcall(createWalk, { shape = p.shape, pos = p.at, rot = p.rot }, false)
      if ok then
        p.id = id
        slotMade(id, p.shape)
        p.hidden = M.farGeoHidden(f, sub)
        if p.hidden then scenetree.findObjectById(id):setHidden(true) end
      else lastError = tostring(id); p.failed = true end
      markFarOf(f)            -- (its square may hand over now: checked this frame, flushFar)
      local ms = now() - t0
      gov:charge(farKind(), ms, 'mid')
      noteUnit('far' .. f.kind, ms, p.shape)
    elseif f and not f.geo and not f.id then
      local t0 = now()
      loadMaterials()
      local ok, id = pcall(createWalk, { shape = f.shape, pos = f.pos }, false)
      if ok then
        f.id = id
        slotMade(id, f.shape)
        updateFarOne(key, f)
      else lastError = tostring(id) end
      local ms = now() - t0
      gov:charge(farKind(), ms, 'mid')
      noteUnit('bldfar', ms, f.shape)
    end
  end
  M.flushFar()
end

-- Server message `roads_drop` {anchorId, key}. (A ghost goes when covered: releaseGhosts.)
function M.onDrop(msg)
  local key = geotile.isKey(msg.key) and geoKey(msg.key) or tileKey(msg.anchorId, msg.key)   -- (a geotile: any anchor's)
  local t = tiles[key]
  if t and t.ghost then return end
  dropTile(key)
  sinceChange = stopwatch.new()
end

-- Another module made, moved or removed colliding objects for the roads (gas stations' props, pump jacks, wind
-- turbines: core.lua wires their onCollide here): rebuilt with the roads' next collision rebuild. With the spot's
-- world (x, y) the prompt flag follows markTileCollider's rule: far from every island the dirt waits (dirtyAt) and
-- is promoted by updateCollideRange's poll when the player comes near, any rebuild in between having made the
-- objects solid. Without a position: prompt, as before (rebases, level end, third-party callers).
function M.markCollisionDirty(x, y)
  if type(x) ~= 'number' or type(y) ~= 'number' then markDirty('mark'); return end
  if M.collideNear({ cx = x, cy = y }, M.TILE_M) then markDirty('mark'); return end
  local gx, gy = math.floor(x / M.TILE_M), math.floor(y / M.TILE_M)
  local sq = gx .. '_' .. gy
  local d = dirtyAt[sq]
  if d then d[1] = reloads + 1
  else dirtyAt[sq] = { reloads + 1, (gx + 0.5) * M.TILE_M, (gy + 0.5) * M.TILE_M } end
end

-- Origin rebase (core.lua finishRebase): the shown tiles move into the new frame (p_new = R*p + t: their TSStatics
-- turned by R, as farfield.transform) and stay as "ghosts" until the new anchor's tiles over them are made
-- (ghostsCovered). Before (2026-10-17, forced rebase at Fells Point) every building, road mesh and sidewalk went at
-- once and came back over ~26 s as the server re-sent the tiles. DecalRoads (no rotation) and anything still queued go
-- now: their positions are the old frame's. A ghost's colliders are not made again (updateCollideRange).
M.GHOST_MAX_S = 120         -- ghosts left after this long go anyway
M.GHOST_FAR_M = 960         -- ... and once farther from the player than this (the server's roads DROP_M; a disc)
-- Pure: m from (x, y) to the square of half-size h round (cx, cy): to its nearest point (Euclidean, as the server's
-- roads.tile_distance; 0 inside).
function M.boxGap(x, y, cx, cy, h)
  local dx = math.max(math.abs(x - cx) - h, 0)
  local dy = math.max(math.abs(y - cy) - h, 0)
  return math.sqrt(dx * dx + dy * dy)
end
M.GHOST_FAR_WAIT_S = 2      -- ... from this long after the rebase on
local ghostSince = nil      -- stopwatch since the last rebase that left ghosts

local WHATS = { 'walk', 'road', 'puddle', 'deck', 'bld', 'bld2', 'bld3', 'bld4', 'bldcol', 'walkcol', 'wire', 'signs', 'tunnel', 'barrier', 'rail', 'rail2', 'rail3', 'railcol', 'railcol2', 'railcol3', 'buscol',
  'exits', 'mileposts', 'merges', 'speeds', 'dirs', 'rsigns', 'autobahn', 'modelRamp', 'modelRampCol' }

-- hello's cliffs ({available, natural, roadCuts}; core.lua): the cliff parts join WHATS, CONTENT_WHATS and SKIN_WHATS
-- (rebuilt in place) when cliffs are on; off (the default) the lists stay exactly the ones without cliffs.
withDeckPieces(WHATS)
withDeckPieces(M.CONTENT_WHATS)
M._cliffBase = {}
for k, list in pairs({ whats = WHATS, content = M.CONTENT_WHATS, skin = M.SKIN_WHATS }) do
  local copy = {}
  for i, w in ipairs(list) do copy[i] = w end
  M._cliffBase[k] = copy
end
local function rebuildParts()
  local function rebuild(list, base, extra)
    for i = #list, 1, -1 do list[i] = nil end
    for _, w in ipairs(base) do list[#list + 1] = w end
    for _, e in ipairs(extra) do for _, w in ipairs(e) do list[#list + 1] = w end end
  end
  local bounds = M._boundariesOn and M.BOUNDARY_WHATS or {}
  local on = M._cliffsOn
  if M._projected then      -- (the one rock face a tile: no strip, no collider)
    rebuild(WHATS, M._cliffBase.whats, { bounds, { 'cliff' } })
    rebuild(M.CONTENT_WHATS, M._cliffBase.content, { bounds, { 'cliff' } })
    rebuild(M.SKIN_WHATS, M._cliffBase.skin, {})
    return
  end
  rebuild(WHATS, M._cliffBase.whats, on and { bounds, M.CLIFF_WHATS, M.CLIFF_STRIPS, M.CLIFF_COLLIDERS } or { bounds })
  rebuild(M.CONTENT_WHATS, M._cliffBase.content, on and { bounds, M.CLIFF_WHATS, M.CLIFF_COLLIDERS } or { bounds })
  rebuild(M.SKIN_WHATS, M._cliffBase.skin, on and { M.CLIFF_STRIPS } or {})
end
function M.configureCliffs(flags, rockReady)
  local projected = type(flags) == 'table' and flags.projected == true and rockReady == true
  local on = projected or type(flags) == 'table' and (flags.natural == true or flags.roadCuts == true) or false
  if on == M._cliffsOn and projected == M._projected then return end
  M._cliffsOn, M._projected = on, projected
  if projected then M._cliffEdge = require('beamngEarth/cliffedge') end
  rebuildParts()
end
-- hello's boundaries (true: the server draws the mapped fences, walls and hedges, BNE_MAPPED_BOUNDARIES; core.lua)
function M.configureBoundaries(on)
  on = on == true
  if on == M._boundariesOn then return end
  M._boundariesOn = on
  rebuildParts()
end

function M.transform(xf, geodesy)
  railparts.transform(xf)
  M.railplace.transform(xf)
  local bx, by, bz, bw = xf:beamngQuat()
  local function moveObj(id, q)
    local o = id and scenetree.findObjectById(id)
    if not o then return end
    local p = o:getPosition()
    local x, y, z = xf:apply(p.x, p.y, p.z)
    o:setPosRot(x, y, z, q[1], q[2], q[3], q[4])
  end
  local function newQ(q)
    local x, y, z, w = geodesy.quatMul(q[1], q[2], q[3], q[4], bx, by, bz, bw)
    return { x, y, z, w }
  end
  local any = false
  for key, t in pairs(tiles) do
    if t.geo then goto continue end        -- (placed again by M.replace)
    t.q = newQ(t.q or { 0, 0, 0, 1 })
    for _, what in ipairs(WHATS) do moveObj(t[what], t.q) end
    for _, id in ipairs(t.objs) do deleteQ[#deleteQ + 1] = id end
    t.objs, t.queued, t.cq = {}, 0, nil
    if t.cx then t.cx, t.cy = xf:apply(t.cx, t.cy, 0) end
    local moved = { xf }                  -- (its rails' routes with them: railPlace; a new list, a new place)
    for i, before in ipairs(t.railMoved or {}) do table.insert(moved, i, before) end
    t.railMoved = moved
    t.ghost = true
    any = true
    ::continue::
  end
  for _, f in pairs(far) do
    if f.id and not f.geo then          -- (far geotiles: placed again by M.replace)
      f.q = newQ(f.q or { 0, 0, 0, 1 })
      moveObj(f.id, f.q)
      f.ghost = true
      any = true
    end
  end
  local function keepNew(list)
    local keep = {}
    for _, q in ipairs(list) do if tiles[q.key] and not tiles[q.key].ghost then keep[#keep + 1] = q end end
    return keep
  end
  walkQ, createQ, parked = keepNew(walkQ), keepNew(createQ), keepNew(parked)
  local fq = {}
  for _, k in ipairs(farQ) do
    local f = far[k:match('^(.-)#') or k]
    if f and not f.ghost then fq[#fq + 1] = k end
  end
  farQ = fq
  if any then ghostSince = stopwatch.new(); sinceChange = stopwatch.new(); markDirty('rebase') end
end

-- Is the square of side M.TILE_M around (cx, cy) covered by made tiles of the current anchor (every one of the new
-- grid's squares it overlaps has a tile with nothing queued)?
-- done: the new grid's squares whose tile is made (madeSquares). signs: the sign tiles' squares instead (a sign
-- tile is no road tile: it never covers a road ghost, nor a road tile a sign ghost)
local function madeSquares(aid, busy, signs)
  local n, done = M.TILE_M, {}
  for key, t in pairs(tiles) do
    if t.anchor == aid and not t.ghost and not t.geo and t.cx and (t.signOnly == true) == (signs == true) then
      done[math.floor(t.cx / n) .. '_' .. math.floor(t.cy / n)] = t.queued <= 0 and not busy[key]
    end
  end
  return done
end
-- True once the road tile of anchor aid under (x, y) is made, no other anchor's road (a rebase's ghost too) is near
-- it, and the collision is rebuilt after (core.floorCheck: a ray found the old session's tunnel floor at a teleport's
-- spot, the car went down onto it and fell when that mesh went, 2026-10-17). Must come after madeSquares.
function M.settledFor(aid, x, y)
  if anchorId ~= aid or #deleteQ > 0 or collisionDirty then return false end
  local n = M.TILE_M
  for _, t in pairs(tiles) do
    -- (a sign tile has no collision; a geotile's old skin, moved from another anchor, counts as another's road)
    local other = (not t.geo and (t.anchor ~= aid or t.ghost)) or (t.geo and t.skin and t.skin.anchor ~= aid)
    if not t.signOnly and other then
      if not t.cx or (math.abs(t.cx - x) < 1.5 * n and math.abs(t.cy - y) < 1.5 * n) then return false end
    end
  end
  local busy = {}
  for _, q in ipairs(walkQ) do busy[q.key] = true end
  if M.geo then
    local k = M.geoKeyAt(x, y)
    return k ~= nil and geoMade(tiles[geoKey(k)], aid, busy)
  end
  return madeSquares(aid, busy)[math.floor(x / n) .. '_' .. math.floor(y / n)] == true
end

local covered0
-- (a ghost square is covered by geotiles too: every geotile within its corners' reach made for the anchor)
local function covered(done, cx, cy, busy)
  if covered0(done, cx, cy) then return true end
  if not M.geo or not anchorObj then return false end
  for _, k in ipairs(M.geoKeysNear(cx, cy, M.TILE_M * 0.71)) do
    if not geoMade(tiles[geoKey(k)], anchorId, busy or {}) then return false end
  end
  return true
end
covered0 = function(done, cx, cy)
  local h, n = M.TILE_M / 2, M.TILE_M
  for gx = math.floor((cx - h) / n), math.floor((cx + h - 1e-6) / n) do
    for gy = math.floor((cy - h) / n), math.floor((cy + h - 1e-6) / n) do
      if not done[gx .. '_' .. gy] then return false end
    end
  end
  return true
end

local function releaseGhosts(player)
  if not ghostSince then return end
  local busyKeys = {}
  for _, q in ipairs(walkQ) do busyKeys[q.key] = true end
  local all = ghostSince() > M.GHOST_MAX_S * 1000
  local left = false
  local done = madeSquares(anchorId, busyKeys)
  local signsDone = madeSquares(anchorId, busyKeys, true)
  local p = player             -- core's player (the camera's focus: a test drive's vehicle is not the player's car)
  for key, t in pairs(tiles) do
    if t.ghost then
      -- (not in the rebase's first GHOST_FAR_WAIT_S: in its frame the player is still read in the old frame, every
      -- ghost looked kilometres away and all went: 46 road tiles -> 0 at each rebase, 2026-10-17)
      local far = p and t.cx and ghostSince() > M.GHOST_FAR_WAIT_S * 1000
        and M.boxGap(p.x, p.y, t.cx, t.cy, M.TILE_M / 2) > M.GHOST_FAR_M
      if all or far or (t.cx and (t.signOnly and covered0(signsDone, t.cx, t.cy) or (not t.signOnly and covered(done, t.cx, t.cy, busyKeys)))) then
        dropTile(key)
        -- a ghost dropped far from every island: its stale collision harms nobody out there, so it rides the lazy
        -- RELOAD_DELETES_S rebuild (its colliders' deletes classify themselves the same way, the deleteQ above)
        if not t.signOnly then
          if M.collideNear(t, M.TILE_M) then markDirty('ghost') else deletesDirty = true end
        end
      else left = true end
    end
  end
  for key, f in pairs(far) do
    if f.ghost then
      if all then
        farLamps(key, f, false)
        if f.id then retireFar(f.id) end
        slotDrop(f.slot)
        far[key] = nil
      else left = true end
    end
  end
  if not left then ghostSince = nil end
end

-- A failed piece invalidates the split for this tile. Keep its working pieces
-- until the whole deck passes the usual player hold at the collision rebuild.
function M._fallbackDeck(t, key)
  if t.deckFallback then return end
  t.deckFallback, t.colWant.deck = true, true
  local deck
  for _, queue in ipairs({walkQ, held, parked}) do
    for i = #queue, 1, -1 do
      local q = queue[i]
      if q.tile == t then
        if M.DECK_PIECE_SET[q.what] then table.remove(queue, i)
        elseif q.what == 'deck' then deck = q end
      end
    end
  end
  for _, w in ipairs(M.DECK_PIECES) do
    t.colWant[w] = nil
    if t.cq then t.cq[w] = nil end
  end
  if deck then
    deck.renderOnly = false
  else
    if t.deck then
      t.oldPart = t.oldPart or {}
      t.oldPart.deck, t.deck = t.deck, nil
    end
    walkQ[#walkQ+1] = {key=key, tile=t, what='deck', geo=t.geo, walk=t.deckWalk, swap=true}
  end
end

local function retireDeckPieces(t)
  for _, w in ipairs(M.DECK_PIECES) do
    if t[w] then retireFar(t[w]); t[w] = nil end
    if t.oldPart and t.oldPart[w] then retireFar(t.oldPart[w]); t.oldPart[w] = nil end
    if t.oldPartSlot then slotDrop(t.oldPartSlot[w]); t.oldPartSlot[w] = nil end
    slotDrop(t.slots[w]); t.slots[w] = nil
    slotDrop(t.slots['x:'..w]); t.slots['x:'..w] = nil
    if t.parts then t.parts[w], t.pls[w], t.exactShape[w], t.exactOf[w] = nil, nil, nil, nil end
  end
end

-- Once per frame (core onUpdate): deletions, then creations, within the governor's budget.
local viewAt = nil  -- core.viewAway(): the camera's { x, y } when it is away from the car, else nil (M.nextWalk)
local prewarmId, prewarmPath, prewarmWant = nil, nil, nil     -- (the materials' prewarm shape, below)
local prewarmXId = nil      -- its sibling in the strips' vertex format (prewarm_x.cdae), when the server wrote one
local prewarmNow

-- The last frame's update in parts (ms; diagnostics: the frame-time probes, 2026-10-29)
M.steps = {}
local stepClock = stopwatch.clock()
local stepT0 = 0
local function step(name)
  local t = stepClock()
  M.steps[name] = t - stepT0
  stepT0 = t
end
function M.update(gov, currentAnchor, player, view, a, dtSim, dtReal)
  M._lodFrame()
  -- A deleted collider stays in the physics cache until a rebuild. Allow a full subsequent update after
  -- that asynchronous rebuild before restoring deep water over its old bore.
  if #waterReleases > 0 then           -- (no table a frame when there is nothing to release)
    local keepWater = {}
    for _, r in ipairs(waterReleases) do
      if r[2] <= waterReloads then sea.release(r[1]) else keepWater[#keepWater + 1] = r end
    end
    waterReleases = keepWater
  end
  waterReloads = reloads
  stepT0 = stepClock()
  viewAt = view
  if a then anchorObj = a end
  if prewarmWant then prewarmNow()
  elseif prewarmId and not scenetree.findObjectById(prewarmId) then   -- (the level loaded again: gone with it)
    prewarmId, prewarmWant = nil, prewarmPath
  end
  if currentAnchor then switchAnchor(currentAnchor) end
  if dtReal then M.stepRails(dtReal) end
  if dtReal then speedtraps.update(not holdActive and player or nil, dtSim, dtReal) end
  step('anchor')
  releaseGhosts(player)
  step('ghosts')
  if M._releaseOrphans then M._releaseOrphans(player) end
  step('orphans')
  while #deleteQ > 0 and gov:try('roadDelete') do
    local t0 = now()
    local did = table.remove(deleteQ)
    local o = scenetree.findObjectById(did)
    local ck = M._contentObjs[did]
    if ck then
      M._contentObjs[did] = nil
      if o then M._contentNote(ck, objectBox(did)) end
    end
    if o then
      if isCollider(o) then
        if not farDeletes[did] and M.nearPlayer(o:getPosition(), M.DELETE_NEAR_M) then markDirty('delete')
        else deletesDirty = true end
      end
      o:delete()
    end
    M._buildingGone(did)
    slotObjGone(did)
    farDeletes[did] = nil
    local ms = now() - t0
    gov:charge('roadDelete', ms)
    noteUnit('delete', ms)
    sinceChange = stopwatch.new()
  end
  while #createQ > 0 and gov:try('roadChunk') do
    local q = table.remove(createQ, 1)
    local t = tiles[q.key]
    if t then
      local t0 = now()
      loadMaterials()
      local ok, id = pcall(createChunk, q.chunk)
      if ok then t.objs[#t.objs + 1] = id else lastError = tostring(id) end
      if ok then M._contentObjs[id] = 'roads'; M._contentNote('roads', objectBox(id)) end
      if ok and M.partMade then M.partMade('road', t, q.skin, id) end
      t.queued = t.queued - 1
      local ms = now() - t0
      gov:charge('roadChunk', ms)
      noteUnit('chunk', ms)
      sinceChange = stopwatch.new()
    end
  end
  step('deletes+chunks')
  releaseHeld()
  step('held')
  updateCollideRange()
  step('collideRange')
  -- (the queue's pop order kept once a frame, not scanned per pop: nextWalk is O(n) a call and its keys do not
  -- change within the frame. The selection is built only once the frame has admitted more than one mesh - a
  -- single-import, budget-blocked or idle frame pays its linear scans as before - and the car's position is read
  -- inside nextWalk / playerIn when there is work, not up front. Small queues keep the per-pop scan.)
  local sortQ = false         -- (false: the per-pop scan; true: the selection is live; 'off': not this frame)
  local admitted = 0
  local forced = nil
  if #walkQ > 0 and sinceUrgent >= M.URGENT_EVERY_FRAMES and not (gov.isHeavyFrame and gov:isHeavyFrame()) then
    local surface
    forced, surface = M.urgentWalk(walkQ, gov.blocked)
    -- (a drawn surface: only into a frame with room for it, governor.lua tryUrgent; else it waits its turn as any mesh)
    if forced and surface and gov.tryUrgent and not gov:tryUrgent(M.walkKind(walkQ[forced].what)) then forced = nil end
  end
  sinceUrgent = sinceUrgent + 1
  local dueSaid = false
  local joinedCliffs
  while #walkQ > 0 do
    -- (lanes, governor.lua: a mesh within NEAR_FIRST_M of the car, or a forced one, is 'near'; the rest 'mid', which
    -- shares with the far tiles while they wait)
    local idx, key, nearest = forced, nil, nil
    if not idx and sortQ == true then
      idx, key = M._selPeek()
      if not idx then M._selClear(); sortQ = 'off' end      -- (walkQ changed under the selection: per-pop scans)
    end
    -- (the pick after WALK_SORT_AFTER admitted meshes, from a long queue: the scan records every key too, and the selection built once
    -- that pick is admitted heapifies them instead of ranking the queue again)
    if not idx then idx, key, nearest = M.nextWalk(walkQ, sortQ == false and admitted >= M.WALK_SORT_AFTER and #walkQ > M.WALK_SORT_MIN) end
    if not idx then break end
    local lane = (key and key > M.NEAR_FIRST_M) and 'mid' or 'near'     -- (no car: as before, unrestricted)
    local kind = M.walkKind(walkQ[idx].what)
    -- (DUE: the queue's nearest mesh within the due reach raises the governor's target; the next one, waiting for
    -- tokens while due work waits, keeps them from the far tiles. Under the selection the remaining due entries
    -- are counted and updated on every removal, forced ones included: a removed mesh no longer reserves budget
    -- against the far tiles.)
    local due = M.DUE and (sortQ == true and M._selDue() or (nearest ~= nil and nearest <= M.dueReach(lastSpeed)))
    if due and not dueSaid and gov.setDue then gov:setDue(true); dueSaid = true end
    if not forced and not gov:try(kind, lane) then
      if due and gov.reserve then gov:reserve(kind) end
      break
    end
    -- (the selection is built when the frame's mesh after the first WALK_SORT_AFTER is admitted: a frame that
    -- admits fewer builds nothing. selBuild refuses a frame with no car, a non-finite car position or a NaN key -
    -- 'off': this frame keeps the per-pop scan, as dev)
    if sortQ == false and admitted >= M.WALK_SORT_AFTER and #walkQ > M.WALK_SORT_MIN then
      sortQ = M._selBuild(true) or 'off'
      if sortQ == true then
        idx, key = M._selPeek()
        if not idx then break end
      end
    end
    local q
    if sortQ == true then
      q = M._selPop()
    else
      q = table.remove(walkQ, idx)
    end
    admitted = admitted + 1
    if forced then forced, sinceUrgent, M.urgentWalks = nil, 0, (M.urgentWalks or 0) + 1 end
    local t = tiles[q.key]
    if t and q.tile and q.tile ~= t then t = nil end
    -- (an entry of an earlier tile under this key: not made)
    -- (only a colliding mesh waits: a render-only one (q.renderOnly: the drawn sidewalks and buildings beside their lean
    -- collision meshes) cannot catch the car, and holding it hid a whole tile's sidewalks while the car stood in their
    -- box: a roundabout's island band was never drawn, 2026-10-17 Harbor Point)
    -- (a staged part of a generation swap is made without collision: nothing to hold it for)
    local staged = q.stage ~= nil and swapState ~= nil and swapState.gen == q.stage
    if q.stage ~= nil and not staged then t = nil end       -- (its swap was given up)
    if staged and not t then                                -- (its tile is gone: the swap cannot be whole)
      swapState.failed = 'the tile of a staged ' .. tostring(q.what) .. ' is gone'
    end
    if t and q.what ~= 'road' and not q.renderOnly and not staged and playerIn(t.colliders[q.what], q.what, t) then
      held[#held + 1] = q           -- the car is on it: made once the car is clear (playerIn)
      t = nil
    end
    -- (BEHIND: a collider whose tile fell behind the moving car while it waited: parked again, not made only to go)
    if t and q.what ~= 'road' and q.what ~= 'wire' and q.what ~= 'modelRampCol' and not q.renderOnly and not staged and M.behindDir()
        and not M.collideNear(t) then
      parked[#parked + 1] = q
      t = nil
    end
    if t and q.edgeRefresh then
      local e = t.cliffEdge
      e.queued = nil
      if not M._projected or not t.cliff or t.exactShape.cliff
          or e.mask == M._cliffEdge.mask(e.links, e.spec, tiles) then t = nil end
    end
    local walk = q.walk
    if t and q.geo then walk = M.geoWalk(t, q.what) end      -- (a geotile's part: placed as the tile is now)
    if t and walk then
      local t0 = now()
      loadMaterials()
      -- The ground behind a projected wall already casts its shadow.
      local edgeMask, edgeSlot
      if M._projected and q.what == 'cliff' then
        walk.noShadow = true
        if t.cliffEdge and t.cliffEdge.spec then
          t.cliffEdge.queued = nil
          edgeMask, edgeSlot = M._cliffEdge.prepare(t, tiles, walk)
        end
      end
      local isRoad = q.what == 'road' or q.what == 'wire' or q.renderOnly   -- render-only meshes
      -- the buildings' and sidewalks' lean meshes are a collision detail (server cdae collision_only): never drawn
      local collide = M.railGate(q.key, q.what)
        or (M.DECK_PIECE_SET[q.what] or q.what == 'bldcol' or q.what == 'walkcol' or q.what == 'modelRampCol' or M.isRailCol(q.what) or q.what == 'buscol' or (M._cliffsOn and M.isCliffCollider(q.what))) and 'Collision Mesh' or not isRoad
      local ok, id = pcall(createWalk, walk, staged and 'None' or collide, q.what:sub(1, 3) == 'bld',
        M.DECK_PIECE_SET[q.what])
      if ok and q.what == 'cliff' and t.cliffEdge and not q.edgeRefresh and not q.swap then
        joinedCliffs = joinedCliffs or {}
        joinedCliffs[#joinedCliffs+1] = t.cliffEdge.links
      end
      if ok and edgeMask then
        M._cliffEdge.installed(t, id, edgeMask, edgeSlot)
        if q.edgeRefresh then M._retire(t.cliff) end
      end
      if ok then slotMade(id, walk.shape, (q.what == 'deck' or q.what == 'tunnel' or M.DECK_PIECE_SET[q.what]) and t.waterguard or nil) end
      if ok and q.what == 'puddle' and not M.puddlesShown then          -- (dry: drawn not at all, M.setPuddles)
        local o = scenetree.findObjectById(id)
        if o then o:setHidden(true) end
      end
      if staged and not ok then                    -- (a shape that cannot be made: the swap must not commit)
        swapState.failed = 'staged ' .. tostring(q.what) .. ': ' .. tostring(id)
      end
      if ok and staged then                        -- a generation swap's part: hidden until M.swapCommit
        local o = scenetree.findObjectById(id)
        if o then o:setHidden(true) end
        swapState.made = swapState.made + 1
        if q.deckStage then q.deckStage.id = id else t.skin.pending = t.skin.pending - 1 end
        swapState.parts[#swapState.parts + 1] = { t = t, what = q.what, id = id, q = q,
          collide = collide and (type(collide) == 'string' and collide or 'Visible Mesh Final') or nil }
      elseif ok and q.skin and t.skin then         -- a new skin's part: the old one's goes (all, with the last)
        t.skin.pending = t.skin.pending - 1
        M.dropOldSkin(t, q.what)
        if t.skin.pending <= 0 then M.dropOldSkin(t) end
      end
      if ok and q.swap and t.oldPart and t.oldPart[q.what] then     -- an exact variant / the base again: swapped
        M._retire(t.oldPart[q.what])
        t.oldPart[q.what] = nil
        if t.oldPartSlot and t.oldPartSlot[q.what] then slotDrop(t.oldPartSlot[q.what]); t.oldPartSlot[q.what] = nil end
      end
      if ok and q.what:match('^bld[234]?$') then M._buildingMade(id, t, q.key) end
      local ck = ok and M.CONTENT_KIND[q.what]
      if ck then        -- (a generation swap's staged part is heard at its deletion only: it replaces what is there)
        M._contentObjs[id] = ck
        if not staged then M._contentNote(ck, objectBox(id)) end
      end
      -- (a deck or road surface: its far bridge piece hides this frame, flushFar)
      if ok and t.geo and (q.what == 'deck' or q.what == 'road') then M._markBridge(t.gkey) end
      if ok and M.partMade then M.partMade(q.what, t, q.skin, id) end     -- (keepup.lua: a debug recorder)
      if ok and not q.deckStage then
        if not isRoad and q.what ~= 'modelRampCol' then t.cq = t.cq or {}; t.cq[q.what] = q end
        if isRoad or staged then t[q.what] = id else       -- (a staged collider: registered at the swap's commit)
          t[q.what] = id; markTileCollider(t); newColliders[#newColliders + 1] = { id, q, objectBox(id) }
          t.colAt = t.colAt or {}; t.colAt[q.what] = now()
        end
      elseif not ok then
        lastError = tostring(id)
        if M.DECK_PIECE_SET[q.what] and not staged then
          log('W', 'beamngEarth', 'roads: using whole deck for ' .. q.key .. ': ' .. lastError)
          M._fallbackDeck(t, q.key)
          -- (the fallback removes and appends queue entries mid-loop: drop the stale selection, and keep the
          -- per-pop scan for the rest of the frame)
          if sortQ == true then M._selClear() end
          sortQ = 'off'
        end
      end
      local ms = now() - t0
      gov:charge(kind, ms, lane)
      noteUnit(tostring(q.what), ms, walk and walk.shape)
      if M.traceTail then M.traceWalk(q.what, kind, ms, lane, #walkQ) end
      sinceChange = stopwatch.new()
    end
  end
  if sortQ == true then M._selClear() end   -- (the frame's selection does not outlive the walk loop; no work without one)
  -- Restore existing neighbours only once the new wall is registered.
  -- Don't append to walkQ while this frame's heap is still in use.
  if joinedCliffs then
    for _, links in ipairs(joinedCliffs) do M._cliffEdge.changed(links, tiles, walkQ) end
  end
  step('walks')
  M.stepRetiring()              -- dropped tiles' buildings whose far LOD is ready: handed over this frame (flushFar)
  updateFar(gov)                -- far buildings: only with the near meshes all made (they share the budget)
  step('far')
  if swapQuiet then
    swapQuiet.frames = swapQuiet.frames - 1
    if swapQuiet.frames <= 0 and swapQuiet.since() >= M.SWAP_QUIET_MS then swapQuiet = nil end
  end
  -- (the time first: the distances, in every frame while a rebuild waits, are not measured within URGENT_GAP_S)
  local urgent = collisionDirty and sinceReload() > M.URGENT_GAP_S * 1000 and (holdActive or dirtySrc.rails
      or M.extDue(extGap(), lastSpeed, sinceReload()) or M.urgentColliders()
      or (#extBoxes > 0 and M.focusDue(extGap)) or M.lateUrgent())
  local due = not swapQuiet and ((collisionDirty and sinceReload() > M.RELOAD_EVERY_S * 1000) or urgent
      or (deletesDirty and sinceReload() > M.RELOAD_DELETES_S * 1000))
  if due and not urgent and M.deferWhileRolling(lastSpeed, sinceReload()) then due = false end
  -- (NEED: a fast car's pending colliders wait for their deadline, not for RELOAD_EVERY_S; what else set the flag
  -- (trees, props, deletes near the car) keeps the timer)
  if due and not urgent and M.NEED and lastSpeed >= M.FAST_MS and M.onlyColliderDirt(dirtySrc) then due = false end
  -- (only late colliders since the last rebuild, below FAST_MS: each is due by its own distance, M.lateUrgent; no
  -- RELOAD_EVERY_S. At speed the timer stays: trees.lua's SOLID_LEAD_S counts on it, the late deadline is the backstop)
  if due and not urgent and lastSpeed < M.FAST_MS and M.onlyLateDirt(dirtySrc) then due = false end
  if due and not holdActive and reloadWaits < M.RELOAD_WAIT_FRAMES and gov.roomFor and not gov:roomFor(M.RELOAD_ROOM_MS) then
    reloadWaits = reloadWaits + 1
    due = false
  end
  -- a committed generation swap: its skins' collision rebuilt as soon as the terrain swap's quiet frames are over,
  -- whatever else would wait (the car is held until it is in effect: swapgen.lua)
  local swapWait = swapState ~= nil and swapState.committed == true
  if swapWait and swapState.reloaded then swapState.frames = swapState.frames + 1 end
  if swapWait and not swapState.reloaded and not swapQuiet then due = true end
  if swapBack and swapBack.reloaded then swapBack.frames = swapBack.frames + 1 end        -- (a rollback's: swapUndo)
  if swapBack and not swapBack.reloaded and not swapQuiet then due = true end
  if due then
    reloadWaits = 0
    local t0 = now()
    logReload(holdActive and 'hold' or urgent and 'urgent' or (collisionDirty and sinceReload() > M.RELOAD_EVERY_S * 1000)
      and 'due' or 'deletes')
    -- (add-ons: the colliders made since the last rebuild are in effect from this one; their box, api contentChanged)
    local cbox = nil
    for _, c in ipairs(newColliders) do
      local b = c[3]
      if b then
        if cbox then
          cbox[1], cbox[2], cbox[3] = math.min(cbox[1], b[1]), math.min(cbox[2], b[2]), math.min(cbox[3], b[3])
          cbox[4], cbox[5], cbox[6] = math.max(cbox[4], b[4]), math.max(cbox[5], b[5]), math.max(cbox[6], b[6])
        else cbox = { b[1], b[2], b[3], b[4], b[5], b[6] } end
      end
    end
    local madeColliders = #newColliders > 0
    noteNewColliders()
    be:reloadCollision()
    if madeColliders then M._contentNote('collision', cbox) end
    require('beamngEarth/perfsummary').note('collision')
    lastReloadAt, reloads = now(), reloads + 1
    collisionDirty, deletesDirty, sinceReload, extBoxes = false, false, stopwatch.new(), {}
    M.clearLate()
    if swapWait and not swapState.reloaded then swapState.reloaded, swapState.frames = true, 0 end
    if swapBack and not swapBack.reloaded then swapBack.reloaded, swapBack.frames = true, 0 end
    local ms = now() - t0
    -- out of the frame's budget, not into the meshes' cost estimate (from PR #41: a ~40 ms rebuild in the roadWalk
    -- EMA held the next sidewalk and building meshes back as if each cost that much more)
    gov:chargeMotion(ms)
    noteUnit('reloadCollision', ms)
  end
  step('collision')
end

-- A colliding mesh (sidewalks, bridge decks) never turns solid around the player's car (2026-10-13: the
-- intermittent NaN drives; a late curb or deck appearing around a vehicle). The server's road tile lists
-- boxes around its pieces (roads.collider_boxes); a mesh the car is in is not made (held) or, made since
-- the last reloadCollision, is removed again before it, and made once the car is clear.
M.PLAYER_R = 3.0    -- m around the player's position (half a car's length, and some)
M.PLAYER_DZ = 2.5   -- m above / below
-- a sidewalk's boxes already reach past its slab by about 1 m (server roads.collider_boxes: half its width + 0.5 m
-- + COLLIDER_MARGIN_M): only the car over the sidewalk itself holds it. With PLAYER_R a car anywhere within ~4 m of a
-- curb held the whole tile's sidewalk collision (one mesh a tile), and a tile made again while the car drove its
-- streets had no solid sidewalks at all (the user, 2026-10-27: "sidewalks are missing collision", Fells Point)
M.WALK_PLAYER_R = 0.0
M.WALK_URGENT_M = 25
M.DECK_BOX_BELOW_M = 2.2    -- a deck box's floor is this far under its lowest surface (server roads.collider_boxes:
                            -- roadmesh.DECK_DEPTH 1.2 + 1.0)
M.DECK_ON_M = 0.2           -- the car's position this far under that surface or less: on the deck (not held)

-- Is world position p within r m (horizontally) of the player's car? (no car: yes, to be safe)
function M.nearPlayer(p, r)
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not veh or not p then return true end
  local q = veh:getPosition()
  local dx, dy = p.x - q.x, p.y - q.y
  return dx * dx + dy * dy <= r * r
end

local function colliderPosition(p, t, what)
  local pp = t and t.geo and t.pls and t.pls[what]
  if not pp then return p end
  local x, y, z = pp.inv:apply(p.x, p.y, p.z)
  return { x = x, y = y, z = z }
end

local function overWalk(p, outline)
  if type(outline) ~= 'table' or #outline < 6 then return true end
  local inside = false
  local x, y = outline[#outline - 1], outline[#outline]
  for i = 1, #outline, 2 do
    local u, v = outline[i], outline[i + 1]
    if (y > p.y) ~= (v > p.y) and p.x < x + (u - x) * (p.y - y) / (v - y) then
      inside = not inside
    end
    local dx, dy = u - x, v - y
    local l2 = dx * dx + dy * dy
    if l2 > 0 then
      local t = math.max(0, math.min(1, ((p.x - x) * dx + (p.y - y) * dy) / l2))
      local ex, ey = p.x - x - t * dx, p.y - y - t * dy
      if ex * ex + ey * ey < 0.18 * 0.18 then return true end
    end
    x, y = u, v
  end
  return inside
end

M.DECK_PIECE_MARGIN_M = 0.5
local deckFootprint = require('beamngEarth/deckfootprint')
playerIn = function(boxes, what, t, footprints)
  -- (a drop hold: the car does not move until its ground and colliders are in, then it is set on top of them)
  if holdActive or type(boxes) ~= 'table' or #boxes == 0 then return false end
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not veh then return false end
  local pos = veh:getPosition()
  local p = colliderPosition(pos, t, what)
  local walk = what == 'walk' or what == 'walkcol'
  local r, dz = walk and M.WALK_PLAYER_R or M.PLAYER_R, M.PLAYER_DZ
  if what == 'barrier' then r = 1.0 end -- only a car intersecting the narrow median holds its collision
  for _, b in ipairs(boxes) do
    local inBox = p.x >= b[1] - r and p.x <= b[4] + r and p.y >= b[2] - r and p.y <= b[5] + r
    if what == 'deck' or M.DECK_PIECE_SET[what] then
      -- Driving onto a late deck should make it immediately. Only hold below
      -- the surface, in the slab or within a car's height underneath it.
      local surf = b[3] + M.DECK_BOX_BELOW_M
      if p.z < surf - M.DECK_ON_M and p.z > surf - M.DECK_BOX_BELOW_M - dz then
        if M.DECK_PIECE_SET[what] and type(b[7]) == 'table' and #b[7] >= 2 then
          if deckFootprint.overlaps(veh, p, t, what, colliderPosition, b, footprints, M.DECK_PIECE_MARGIN_M, r) then
            return true
          end
        elseif inBox then return true end
      end
    elseif inBox and p.z >= b[3] - dz and p.z <= b[6] + dz and (not walk or overWalk(p, b[7])) then
      return true
    end
  end
  return false
end

releaseHeld = function()
  if #held == 0 then return end
  local keep, footprints = {}, {}
  for _, q in ipairs(held) do
    local t = tiles[q.key]
    if t then
      if playerIn(t.colliders[q.what], q.what, t, footprints) then keep[#keep + 1] = q else walkQ[#walkQ + 1] = q end
    end
  end
  held = keep
end

noteNewColliders = function()
  local removed, footprints = 0, {}
  for _, c in ipairs(newColliders) do
    local q = c[2]
    local t = tiles[q.key]
    if t and t[q.what] == c[1] and playerIn(t.colliders[q.what], q.what, t, footprints) then
      local o = scenetree.findObjectById(c[1])
      if o then o:delete() end
      M._buildingGone(c[1])
      slotObjGone(c[1])
      t[q.what] = nil
      if not (t.deckFallback and M.DECK_PIECE_SET[q.what]) then held[#held + 1] = q end
      removed = removed + 1
      M.solidAround = (M.solidAround or 0) + 1
      log('I', 'beamngEarth', 'roads: a ' .. tostring(q.what) .. ' mesh around the player held until it is clear')
    elseif t and t.deckFallback and t.deck == c[1] then
      retireDeckPieces(t)
    elseif t and q.what == 'modelRampCol' and t.modelRampCol == c[1] then
      M.noteRampCollider(t, c[1])
    end
  end
  newColliders = {}
  return removed
end
M._noteNewColliders = noteNewColliders

-- The player's position and motion now: p (vec3) and its unit horizontal direction at FAST_MS or more, else nil.
playerNow = function()
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not veh then return nil end
  return veh:getPosition(), lastDir
end
M._playerNow = playerNow

-- The last RELOAD_LOG collision rebuilds, why and what they made solid (M.reloadLog(); diagnostics):
-- { at = os.clock() s, why = 'urgent' | 'due' | 'deletes' | 'hold' | 'commit', v = m/s, n = colliders made since the
--   last one, kinds = { what = n }, gap = the nearest one's distance (m), reach = needReach, src = { dirty source = n },
--   walkQ, parked }
M.RELOAD_LOG = 300
local reloadLog = {}
logReload = function(why)
  local kinds, gap = {}, math.huge
  local p = playerNow()
  for _, c in ipairs(newColliders) do
    local w = c[2] and c[2].what or '?'
    kinds[w] = (kinds[w] or 0) + 1
    local ok, d = pcall(M.colliderGap, c, p)
    if ok and d < gap then gap = d end
  end
  local e = { at = os.clock(), why = why, v = math.floor(lastSpeed * 10 + 0.5) / 10, n = #newColliders, kinds = kinds,
    gap = gap < math.huge and math.floor(gap) or -1, reach = math.floor(M.needReach(lastSpeed)), src = dirtySrc,
    walkQ = #walkQ, parked = #parked, held = #held }
  local okE, ext = pcall(extGap)                -- (the nearest of other modules' boxes, and of the late cells)
  e.ext = okE and ext and math.floor(ext) or -1
  local okL, late = pcall(M._lateGap)
  e.late = okL and late and math.floor(late) or -1
  dirtySrc = {}
  reloadLog[#reloadLog + 1] = e
  if #reloadLog > M.RELOAD_LOG then table.remove(reloadLog, 1) end
end
function M.reloadLog() return reloadLog end

-- Which walkQ entry to make next (index): the road meshes and colliders before the render-only meshes (drawn
-- buildings, wires), each by the distance to its tile's centre (behind a fast car counting three times): the tiles
-- the car reaches first (the user, 2026-10-19: high speeds, the road texture struggling to keep up). A render-only
-- mesh by its distance to the camera instead when that is nearer (viewAt: what is drawn follows the camera).
-- SURFACE_FIRST: the drawn ground surfaces (a skin's road mesh with its markings, its sidewalks) rank with the colliders
-- by the same distance, not after every one of them (a building's collision mesh 600 m ahead came before the sidewalk
-- the car was about to reach: keep-up measure 2026-11-13, tools/keepup.py). false: as before.
M.SURFACE_FIRST = true
local function walkCentre(t, what)
  local boxes = M.DECK_PIECE_SET[what] and t.colliders and t.colliders[what]
  local b = boxes and boxes[1]
  if not b then return t.cx, t.cy end
  local x, y = (b[1]+b[4])*0.5, (b[2]+b[5])*0.5
  local pp = t.pls and t.pls[what]
  if pp then return pp.xf:apply(x, y, (b[3]+b[6])*0.5) end
  return x, y
end

-- One walkQ entry's nextWalk key: k (the ranking key, after the render-only and the drive-first adjustments),
-- rk (the key before them: `nearest`), behind. Shared by nextWalk and the walk loop's once-a-frame sort, so the
-- two rank identically. fresh: the first entry of a scan (p, dir and viewAt fixed for the scan). Within a scan,
-- adjacent entries of a tile share the tile's position costs (its centre's and the camera's: a pure cache, the
-- same values recomputed); split deck colliders each have their own centre. (The memo is block-local, not a
-- file-scope local: the main chunk's locals and M.update's upvalues are near LuaJIT's limits.)
local walkEntryKey
do
  local memoKey, memoT, memoCost, memoBehind, memoCam
  walkEntryKey = function(e, p, dir, fresh)
    if fresh or e.key ~= memoKey then
      memoKey, memoT = e.key, tiles[e.key]
      memoCost, memoBehind, memoCam = nil, nil, nil
    end
    local t = memoT
    local deckPiece = M.DECK_PIECE_SET[e.what]
    local k, behind = memoCost, memoBehind
    if deckPiece or k == nil then
      k, behind = 1e9, false
      if t and t.cx then
        local cx, cy = walkCentre(t, e.what)
        local dx, dy = cx - p.x, cy - p.y
        if dir then       -- moving: by the way along the path ahead, sideways counting SIDE_PENALTY times (the server's
          local along = dx * dir.x + dy * dir.y               -- roads.path_key); behind the car after all of those
          if along < -M.TILE_M / 2 then                       -- (its centre half a tile behind: left behind)
            k, behind = math.sqrt(dx * dx + dy * dy) * 3 + M.LEAD_MAX_M, true
          else
            local side = math.abs(dx * dir.y - dy * dir.x)
            if deckPiece then k = math.sqrt(dx * dx + dy * dy) + (M.SIDE_PENALTY - 1) * side
            else k = math.max(0, along) + M.SIDE_PENALTY * math.max(0, side - M.TILE_M / 2) end
          end
        else k = math.sqrt(dx * dx + dy * dy) end
      end
      if not deckPiece then memoCost, memoBehind = k, behind end
    end
    local drawn = e.renderOnly or e.what == 'wire'
    if viewAt and drawn and t and t.cx then
      if memoCam == nil then
        local vx, vy = t.cx - viewAt.x, t.cy - viewAt.y
        memoCam = math.sqrt(vx * vx + vy * vy)
      end
      if memoCam < k then k, behind = memoCam, false end
    end
    local rk = k
    if drawn and e.what ~= 'deck' and not (M.SURFACE_FIRST and (e.what == 'road' or e.what == 'walk')) then
      k = k + (M.RENDER_AFTER_M or 1e6)
    end
    if deckPiece then
      k = k - M.DRIVE_FIRST_M
    elseif not e.renderOnly and (e.what == 'deck' or e.what == 'tunnel') then
      k = math.max(0, k - M.DRIVE_FIRST_M)
    end
    return k, rk, behind
  end
end

-- Also returns the key, and the queue's nearest mesh (m: its key before RENDER_AFTER_M, nil for those left behind; the
-- DUE test). rec (the walk loop only, q = walkQ): the scan also records each entry's key and due flag for selBuild
-- (selKey, selDueF; selRecN = #q, or -1 when a key is NaN; selRecDue = the due count).
function M.nextWalk(q, rec)
  if #q == 0 then return 1 end
  local p = playerNow()
  if not p then return 1 end
  local dir = orderDir
  local best, bestKey, nearest = 1, math.huge, nil
  rec = rec and q == walkQ
  local reach, nd, bad = rec and M.dueReach(lastSpeed), 0, false
  for i, e in ipairs(q) do
    local k, rk, behind = walkEntryKey(e, p, dir, i == 1)
    if not behind and (not nearest or rk < nearest) then nearest = rk end
    if k < bestKey then best, bestKey = i, k end
    if rec then
      local d = not behind and rk <= reach
      selKey[i], selDueF[i] = k, d
      if d then nd = nd + 1 end
      if k ~= k or rk ~= rk then bad = true end
    end
  end
  if rec then selRecN, selRecDue = bad and -1 or #q, nd end
  return best, bestKey, nearest
end

do
  -- (the selection's binary min-heap: h holds queue positions, ordered by K[position], exact ties by position -
  -- the order repeated nextWalk pops in. Keys are never NaN here: selBuild and _selOrder refuse those.)
  local function siftDown(h, K, i, n)
    local x = h[i]
    local kx = K[x]
    while true do
      local c = i + i
      if c > n then break end
      local hc = h[c]
      local kc = K[hc]
      if c < n then
        local hd = h[c + 1]
        local kd = K[hd]
        if kd < kc or (kd == kc and hd < hc) then c, hc, kc = c + 1, hd, kd end
      end
      if kc < kx or (kc == kx and hc < x) then h[i] = hc; i = c else break end
    end
    h[i] = x
  end
  local function heapify(h, K, n)
    for i = 1, n do h[i] = i end
    for i = math.floor(n / 2), 1, -1 do siftDown(h, K, i, n) end
  end
  local function heapPop(h, K, n)          -- removes the top; returns the new size
    h[1] = h[n]
    h[n] = nil
    n = n - 1
    if n > 1 then siftDown(h, K, 1, n) end
    return n
  end

  -- Pure: the entries of q in the selection's pop order (what the walk loop keeps once a frame instead of
  -- scanning per pop), the queue's nearest (min rk of the non-behind entries), and the full-precision keys
  -- aligned with the order (keys: after the render/drive adjustments, the lane test). Exact key ties keep the
  -- queue's order. The M.update loop's selBuild is this over walkQ, plus the removal bookkeeping. A non-finite
  -- car position or any NaN key (a NaN car position has been seen in game): the order is the repeated nextWalk
  -- one itself, as selBuild refuses such a frame (NaN compares false both ways: no heap order matches dev's).
  function M._selOrder(q)
    local p, dir = playerNow(), orderDir
    if not p or #q == 0 then return q, nil, nil end
    local n = #q
    local ks = {}
    local nearest = nil
    local finite = p.x - p.x == 0 and p.y - p.y == 0
    for i = 1, n do
      local k, rk, behind = walkEntryKey(q[i], p, dir, i == 1)
      ks[i] = k
      if k ~= k or rk ~= rk then finite = false end
      if not behind and (not nearest or rk < nearest) then nearest = rk end
    end
    local out, keys = {}, {}
    if not finite then
      local live = {}
      for i = 1, n do live[i] = q[i] end
      local _, _, nearest0 = M.nextWalk(live)
      while #live > 0 do
        local i, k = M.nextWalk(live)
        out[#out + 1], keys[#keys + 1] = live[i], k
        table.remove(live, i)
      end
      return out, nearest0, keys
    end
    local h, m = {}, n
    heapify(h, ks, n)
    for oi = 1, n do
      local i = h[1]
      out[oi], keys[oi] = q[i], ks[i]
      m = heapPop(h, ks, m)
    end
    return out, nearest, keys
  end

  -- Builds the frame's selection over walkQ (called once a second mesh has been admitted). useRec: take the keys
  -- the scan of that pick recorded (nextWalk(walkQ, true)) when they cover the queue as it is; else rank the
  -- queue here. Returns true when built; false (nothing kept) with no car, a non-finite car position or any NaN
  -- key: NaN compares false both ways, so no order matches dev's per-pop scan (which keeps the queue head with
  -- its +inf start key there, the 'mid' lane); that frame keeps the per-pop scan.
  selBuild = function(useRec)
    local p, dir = playerNow(), orderDir
    local n = #walkQ
    local rec = useRec and selRecN or 0
    selRecN = 0
    if not p or p.x - p.x ~= 0 or p.y - p.y ~= 0 or rec == -1 or n == 0 then return false end
    for i = n + 1, selB do selQ[i] = nil end   -- (a longer selection a frame did not finish: its tail dropped)
    local due = 0
    if rec == n then
      due = selRecDue
    else
      local reach = M.dueReach(lastSpeed)
      for i = 1, n do
        local k, rk, behind = walkEntryKey(walkQ[i], p, dir, i == 1)
        if k ~= k or rk ~= rk then return false end
        local d = not behind and rk <= reach
        selKey[i], selDueF[i] = k, d
        if d then due = due + 1 end
      end
    end
    for i = 1, n do selQ[i] = walkQ[i] end
    heapify(selHeap, selKey, n)
    selN, selB, selGoneN, peekI, dueN = n, n, 0, nil, due
    M.selBuilt = (M.selBuilt or 0) + 1      -- (diagnostics; the tests: built at most once a frame)
    return true
  end

  -- (the walkQ index of built position i now: i less the positions popped before it)
  local function liveIndex(i)
    local idx = i
    for g = 1, selGoneN do if selGone[g] < i then idx = idx - 1 end end
    return idx
  end

  -- The selection's next entry as a walkQ index, with its full-precision ranking key (the lane test); nil when
  -- it is spent or walkQ no longer holds that entry there (changed under the selection: the caller drops it).
  -- Remembers the entry for selPop.
  selPeek = function()
    peekI = nil
    if selN == 0 then return nil end
    local i = selHeap[1]
    local idx = liveIndex(i)
    if walkQ[idx] ~= selQ[i] then return nil end
    peekI = i
    return idx, selKey[i]
  end

  -- Removes the peeked entry from walkQ with table.remove (the survivors keep their queue order) and from the
  -- heap; the DUE count follows (selDueF). Returns the entry.
  selPop = function()
    local i = peekI
    peekI = nil
    if not i or selN == 0 or selHeap[1] ~= i then return nil end
    local idx = liveIndex(i)
    local e = selQ[i]
    if walkQ[idx] ~= e then return nil end
    table.remove(walkQ, idx)
    selN = heapPop(selHeap, selKey, selN)
    selGoneN = selGoneN + 1
    selGone[selGoneN] = i
    if selDueF[i] then dueN = dueN - 1 end
    return e
  end

  -- Are any remaining entries within the due reach? (the DUE test; updated on every removal - a forced urgent
  -- pop happens before the selection is built, so it is simply not counted in)
  selDue = function() return dueN > 0 end

  -- Clears the frame's selection (called after a walk loop that built one, and where a mid-loop fallback
  -- invalidates it): selQ's built slots are emptied (releasing the queue entries; a plain array loop, run only
  -- on a frame that built), the number arrays keep their size for the next recording scan (replacing them made
  -- every build regrow them: ~1.4 scans of a 25,000 queue, micro-benchmark). Nothing walks them with pairs().
  selClear = function()
    for i = 1, selB do selQ[i] = nil end
    selN, selB, selGoneN, peekI, dueN, selRecN, selRecDue = 0, 0, 0, nil, 0, 0, 0
  end
end

M._selBuild, M._selPeek, M._selPop, M._selDue, M._selClear = selBuild, selPeek, selPop, selDue, selClear

-- The road tiles whose drawn surfaces are urgent (URGENT_SURFACES): the one under the car at p and those it reaches
-- within URGENT_SURFACE_S along dir (a set of tile keys; geotiles and anchor tiles alike).
local function surfaceKeys(p, dir, v)
  local keys = {}
  local function add(x, y)
    if anchorObj then
      local g = M.geoKeyAt(x, y)
      if g then keys[geoKey(g)] = true end
    end
    if anchorId then keys[tileKey(anchorId, math.floor(x / M.TILE_M) .. '_' .. math.floor(y / M.TILE_M))] = true end
  end
  add(p.x, p.y)
  if dir then
    local d = math.max(M.URGENT_SURFACE_MIN_M, (v or 0) * M.URGENT_SURFACE_S)
    add(p.x + dir.x * d * 0.5, p.y + dir.y * d * 0.5)
    add(p.x + dir.x * d, p.y + dir.y * d)
  end
  return keys
end
M._surfaceKeys = surfaceKeys

-- Give a deck, tunnel or sidewalk the player is about to reach an import slot during loading; else (URGENT_SURFACES)
-- the drawn road or sidewalks of the tile under the car or just ahead (the roads before the sidewalks, the nearer tile
-- first) - not in the governor's quiet frames round a heavy op (quiet: a heavy frame must stay a lone spike, and
-- what is only drawn can wait the two frames). Also returns whether it is such a surface: those still ask the governor
-- (tryUrgent: never into a frame already busy or a bucket deep in debt), the decks, tunnels and sidewalk colliders not.
function M.urgentWalk(q, quiet)
  local p = playerNow()
  if not p then return nil end
  local dir = orderDir
  local reach = math.max(150, lastSpeed * M.URGENT_S) + M.TILE_M * 0.71
  local best, bd = nil, math.huge
  for i, e in ipairs(q) do
    local t = tiles[e.key]
    if not e.renderOnly and (e.what == 'deck' or e.what == 'tunnel' or M.DECK_PIECE_SET[e.what]) then
      if t and t.cx and not t.ghost and (not e.tile or e.tile == t) then
        local cx, cy = walkCentre(t, e.what)
        local dx, dy = cx - p.x, cy - p.y
        local d = math.sqrt(dx * dx + dy * dy)
        if d <= reach and d < bd and (not dir or dx * dir.x + dy * dir.y > -M.TILE_M / 2) then best, bd = i, d end
      end
    elseif e.what == 'walkcol' and t and not t.ghost and (not e.tile or e.tile == t) then
      local at = colliderPosition(p, t, e.what)
      for _, b in ipairs(t.colliders.walkcol or {}) do
        if b[7] and at.z >= b[3] - 2 and at.z <= b[6] + 2 then
          local dx = math.max(b[1] - at.x, at.x - b[4], 0)
          local dy = math.max(b[2] - at.y, at.y - b[5], 0)
          local d = math.sqrt(dx * dx + dy * dy)
          if d <= M.WALK_URGENT_M and d < bd then best, bd = i, d end
        end
      end
    end
  end
  if best or not M.URGENT_SURFACES or quiet then return best, false end
  local keys = nil
  for i, e in ipairs(q) do
    local col = lastSpeed >= M.FAST_MS and (e.what == 'bldcol' or e.what == 'walkcol')
    if (e.what == 'road' or e.what == 'walk' or col) and e.stage == nil then
      keys = keys or surfaceKeys(p, dir, lastSpeed)
      local t = keys[e.key] and tiles[e.key]
      if t and t.cx and not t.ghost and (not e.tile or e.tile == t) then
        local dx, dy = t.cx - p.x, t.cy - p.y
        -- At highway speed finish the nearer tile (including its lean collision)
        -- before drawing the next one's road. Preserve queue order for equal costs.
        local bias = lastSpeed >= M.FAST_MS and (col and 2 or 1) or 1e4
        local d = math.sqrt(dx * dx + dy * dy) + (e.what == 'road' and 0 or bias)
        if d < bd then best, bd = i, d end
      end
    end
  end
  return best, best ~= nil
end

-- A made object's world box { x0, y0, z0, x1, y1, z1 } (nil: none)
objectBox = function(id)
  local o = scenetree.findObjectById(id)
  if not o or not o.getWorldBox then return nil end
  local ok, wb = pcall(o.getWorldBox, o)
  if not ok or not wb or not wb.minExtents then return nil end
  local lo, hi = wb.minExtents, wb.maxExtents
  if not (lo.x <= hi.x and lo.y <= hi.y) or hi.x - lo.x > 1e5 then return nil end   -- (an empty / unset box)
  return { lo.x, lo.y, lo.z, hi.x, hi.y, hi.z }
end

-- Pure: horizontal distance (m) from (x, y) to box b { x0, y0, _, x1, y1 }
function M.boxGap2(b, x, y)
  local dx = math.max(b[1] - x, 0, x - b[4])
  local dy = math.max(b[2] - y, 0, y - b[5])
  return math.sqrt(dx * dx + dy * dy)
end

-- Pure: did only late colliders (M.requestLate) set the flag? src: { source = n }
function M.onlyLateDirt(src)
  local any = false
  for k in pairs(src or {}) do
    if k ~= 'requestLate' then return false end
    any = true
  end
  return any
end

-- Pure: did only made colliders (markTileCollider, their promotion near the car) set the flag? src: { source = n }
function M.onlyColliderDirt(src)
  for k in pairs(src or {}) do
    if k ~= 'tile' and k ~= 'tileNear' then return false end
  end
  return true
end

-- The distance (m) within which a pending collider must be solid at speed v (m/s): NEED_S of driving (URGENT_S at
-- FAST_MS and over), NEED_MIN_M at least, plus NEED_PAD_M.
function M.needReach(v)
  v = v or 0
  return math.max(M.NEED_MIN_M, v * (v >= M.FAST_MS and M.URGENT_S or M.NEED_S)) + M.NEED_PAD_M
end

-- The distance (m) within which a pending collider is made solid even right after a rebuild (NEED_GAP_S)
function M.hardReach(v)
  v = v or 0
  return math.max(M.NEED_HARD_MIN_M, v * M.NEED_HARD_S) + M.NEED_PAD_M
end

-- How far (m, horizontally) the player's car is from collider entry c { id, walkQ entry, world box }: its pieces' boxes
-- (t.colliders: sidewalks, decks) where the tile lists them, else the object's world box, else the tile's square
-- (centre less the half-diagonal). 0 without a car or a tile. Beyond `cutoff` (m) the answer may be any distance over
-- it (the pieces' bounding box: a tile's sidewalks are hundreds of boxes).
function M.colliderGap(c, p, cutoff)
  p = p or playerNow()
  local q = c[2]
  local t = q and tiles[q.key]
  if not p or not t then return 0 end
  local boxes = t.colliders and t.colliders[q.what]
  if type(boxes) == 'table' and #boxes > 0 then
    local x, y = p.x, p.y                           -- (colliderPosition's, without its table: every frame, each focus)
    local pp = t.geo and t.pls and t.pls[q.what]
    if pp then x, y = pp.inv:apply(p.x, p.y, p.z) end
    local all = c[4]
    if not all or all.boxes ~= boxes then           -- (the pieces' bounding box, in their frame)
      all = { math.huge, math.huge, 0, -math.huge, -math.huge, 0, boxes = boxes }
      for _, b in ipairs(boxes) do
        all[1], all[2] = math.min(all[1], b[1]), math.min(all[2], b[2])
        all[4], all[5] = math.max(all[4], b[4]), math.max(all[5], b[5])
      end
      c[4] = all
    end
    local lower = M.boxGap2(all, x, y)
    if cutoff and lower > cutoff then return lower end
    local best = math.huge
    for _, b in ipairs(boxes) do
      local d = M.boxGap2(b, x, y)
      if d < best then best = d end
    end
    return best
  end
  if c[3] then return M.boxGap2(c[3], p.x, p.y) end
  if not t.cx then return 0 end
  local dx, dy = t.cx - p.x, t.cy - p.y
  return math.max(0, math.sqrt(dx * dx + dy * dy) - M.TILE_M * 0.71)
end

-- The nearest collider made since the last rebuild (m; math.huge: none; beyond cutoff: any distance over it)
function M.needDistance(cutoff, p)
  p = p or playerNow()
  local best = math.huge
  for _, c in ipairs(newColliders) do
    local d = M.colliderGap(c, p, cutoff)
    if d < best then best = d end
  end
  return best
end

-- Is a collider made since the last rebuild one the car reaches soon (its tile within URGENT_S of driving, 150 m at
-- least)? Then the rebuild runs now, not after RELOAD_EVERY_S.
-- Pure: does a non-urgent collision rebuild wait (ROLL_MIN_MS, ROLL_DEFER_S above)? speed: the player's car's ground
-- speed (m/s, nil: unknown), sinceMs: ms since the last rebuild.
function M.deferWhileRolling(speed, sinceMs)
  if not speed or speed < M.ROLL_MIN_MS or speed >= M.FAST_MS then return false end
  return (sinceMs or 0) < M.ROLL_DEFER_S * 1000
end

function M.urgentColliders()
  if #newColliders == 0 then return false end
  local p = playerNow()
  if not p then return true end
  if M.NEED then
    local reach = M.needReach(lastSpeed)
    local d = M.needDistance(reach)
    if d <= reach and (d <= M.hardReach(lastSpeed) or sinceReload() >= M.NEED_GAP_S * 1000) then return true end
    return M.focusDue(M.needDistance, true) -- (or another car about to reach one)
  end
  local reach = math.max(150, lastSpeed * M.URGENT_S) + M.TILE_M * 0.71
  for _, c in ipairs(newColliders) do
    local t = tiles[c[2].key]
    if t and t.cx then
      local dx, dy = t.cx - p.x, t.cy - p.y
      if dx * dx + dy * dy <= reach * reach then return true end
    end
  end
  return false
end

-- Are colliders made since the last rebuild due for another vehicle (collisionfoci's foci)? gap(cutoff, p): the
-- distance (m) from point p to the nearest of them. Their speed unknown: for another player's car (a focus with trees:
-- other players' and player-spawned cars) due within needReach(FOCUS_NEED_MS) by the same NEED rule; with traffic
-- set, for an AI traffic car too, within hardReach(FOCUS_NEED_MS) only (the roads' colliders: its island makes them
-- again as it comes; the trees have none round traffic). (Codex review, 2026-11-14: BEHIND drops what lies behind the
-- active car, a following car's island has it made again, and only the active car's distance made a rebuild due.)
M.FOCUS_NEED_MS = 25
function M.focusDue(gap, traffic)
  if #foci == 0 then return false end
  local reach, hard = M.needReach(M.FOCUS_NEED_MS), M.hardReach(M.FOCUS_NEED_MS)
  local pz = nil
  local at = nil            -- (one position for all the foci: gap only reads it)
  for _, f in ipairs(foci) do
    if f.x and (f.trees or traffic) then
      -- (a whole position: a geotile's pieces are placed by a 3D transform; far cars' foci (farcars.lua) carry no z)
      if not f.z and not pz then local p = playerNow(); pz = p and p.z or 0 end
      at = at or {}
      at.x, at.y, at.z = f.x, f.y, f.z or pz
      local d = gap(f.trees and reach or hard, at)
      if d <= hard or (f.trees and d <= reach and sinceReload() >= M.NEED_GAP_S * 1000) then return true end
    end
  end
  return false
end

-- core swapped the terrain block's .ter this frame (terrain.swap): no collision rebuild until it has settled.
function M.terrainSwapped() swapQuiet = { frames = M.SWAP_QUIET_FRAMES, since = stopwatch.new() } end
function M.swapQuiet() return swapQuiet ~= nil end

-- core's drop hold on / off: while it holds, colliders around the frozen car are made (not held for it) and rebuilt
-- at once, so the hold can wait for them (M.readyAround) and set the car on top.
function M.setHold(on) holdActive = on and true or false end

-- Are the road tiles of anchor aid within r of (x, y) all in, their colliders (decks, tunnels, sidewalks, buildings)
-- made and solid (made before the last collision rebuild)? Only what collides counts: the drawn road surface, building
-- facades and wires come when they come (in Manhattan they kept a drop hold 20 s). Roads off: yes.
function M.readyAround(aid, x, y, r)
  if not M.enabled then return true end
  if anchorId ~= aid then return false end
  local busy = {}
  for _, q in ipairs(walkQ) do
    if not q.renderOnly and q.what ~= 'road' and q.what ~= 'wire' then busy[q.key] = true end
  end
  local n = M.TILE_M
  if M.geo then           -- (geotiles: those whose quads come within r, their skins this anchor's)
    for _, k in ipairs(M.geoKeysNear(x, y, r)) do
      local key = geoKey(k)
      local t = tiles[key]
      if not t or busy[key] or not t.skin or t.skin.anchor ~= aid then return false end
      for what in pairs(t.colWant or {}) do
        if not t[what] or ((t.colAt and t.colAt[what]) or math.huge) >= lastReloadAt then return false end
      end
    end
    return true
  end
  for gx = math.floor((x - r) / n), math.floor((x + r) / n) do
    for gy = math.floor((y - r) / n), math.floor((y + r) / n) do
      local key = tileKey(aid, gx .. '_' .. gy)
      local t = tiles[key]
      if not t or t.ghost or busy[key] then return false end
      for what in pairs(t.colWant or {}) do
        if not t[what] or ((t.colAt and t.colAt[what]) or math.huge) >= lastReloadAt then return false end
      end
    end
  end
  return true
end

-- The buildings of the road tiles whose buildings are made, within r m of (x, y) in the current anchor's world (api.lua
-- loadedBuildings): from each tile's collider boxes (server buildings.collider_boxes: a building's footprint box from
-- FOUNDATION_M under its lowest ground to TOP_PAD_M over its roof; not the open parking decks, bridges and landmark
-- frames, which have none). Appends { x, y (the box's centre), z (its lowest ground), top (its roof), sizeX, sizeY (the
-- footprint box), dist (m from (x, y) to the box, 0 inside) } to out. A read on demand: no state, nothing per frame.
M.BLD_BOX_FOUNDATION_M, M.BLD_BOX_TOP_PAD_M = 0.6, 6.0
function M.buildingBoxesNear(x, y, r, out)
  out = out or {}
  if not M.enabled or not anchorId then return out end
  local function add(t, pp)
    local boxes = t.colliders and t.colliders.bld
    if type(boxes) ~= 'table' or not t.bld then return end
    for _, b in ipairs(boxes) do
      local cx, cy = (b[1] + b[4]) / 2, (b[2] + b[5]) / 2
      local z0, z1 = b[3] + M.BLD_BOX_FOUNDATION_M, b[6] - M.BLD_BOX_TOP_PAD_M
      local wx, wy, wz = cx, cy, z0
      if pp then wx, wy, wz = pp.xf:apply(cx, cy, z0) end      -- (a geotile's: placed as its mesh)
      local sx, sy = b[4] - b[1], b[5] - b[2]
      local gx, gy = math.max(math.abs(wx - x) - sx / 2, 0), math.max(math.abs(wy - y) - sy / 2, 0)
      local d = math.sqrt(gx * gx + gy * gy)
      if d <= r then
        out[#out + 1] = { x = wx, y = wy, z = wz, top = wz + (z1 - z0), sizeX = sx, sizeY = sy, dist = d }
      end
    end
  end
  if M.geo then
    for _, k in ipairs(M.geoKeysNear(x, y, r)) do
      local t = tiles[geoKey(k)]
      local pp = t and t.pls and t.pls.bld
      if pp and t.anchorObj == anchorObj and not t.orphan then add(t, pp) end
    end
    return out
  end
  local n = M.TILE_M
  for gx = math.floor((x - r) / n), math.floor((x + r) / n) do
    for gy = math.floor((y - r) / n), math.floor((y + r) / n) do
      local t = tiles[tileKey(anchorId, gx .. '_' .. gy)]
      if t and not t.ghost then add(t, nil) end
    end
  end
  return out
end

-- Something else made colliding objects near the player (trees.lua's Forest items): rebuild collision at the
-- next throttled slot. With box { x0, y0, z0, x1, y1, z1 } round them they are due like a collider of the roads, by the
-- car's distance to the box as it drives (urgentColliders' NEED rule: within needReach, at once within hardReach, else
-- NEED_GAP_S after the last rebuild): trees made solid again round a car that turned back to them (BEHIND), or late.
-- EXT_BOXES kept at most (more: merged into the last).
M.EXT_BOXES = 64
function M.requestCollision(box)
  markDirty('request')
  if type(box) ~= 'table' or type(box[1]) ~= 'number' then return end
  if #extBoxes >= M.EXT_BOXES then
    local b = extBoxes[#extBoxes]
    b[1], b[2], b[4], b[5] = math.min(b[1], box[1]), math.min(b[2], box[2]), math.max(b[4], box[4]), math.max(b[5], box[5])
  else
    extBoxes[#extBoxes + 1] = { box[1], box[2], 0, box[4], box[5], 0 }
  end
end
-- Colliders made far ahead that may wait for any rebuild, but no longer than the car's coming within hardReach of them
-- (no NEED_GAP_S wait, whatever the rolling deferral ROLL_DEFER_S holds back): trees.lua's items made solid at their
-- reach radius (REACH). pts: { x1, y1, x2, y2, ... }, kept by LATE_CELL_M cell (a cell's square counts as near as its
-- nearest point: a box round a pass's items spanned the road ahead and came due at once). Taken by any rebuild.
M.LATE_CELL_M = 16
function M.requestLate(pts)
  markDirty('requestLate')
  local c = M.LATE_CELL_M
  for i = 1, #pts - 1, 2 do
    local gx, gy = math.floor(pts[i] / c), math.floor(pts[i + 1] / c)
    local k = gx .. '_' .. gy
    if not lateCells[k] then lateCells[k] = { gx * c, gy * c }; lateN = lateN + 1 end
  end
end
-- The distance (m) from the car to the nearest late cell (nil: none; 0: no car).
local function lateGap()
  if lateN == 0 then return nil end
  local p = playerNow()
  if not p then return 0 end
  local best, c = math.huge, M.LATE_CELL_M
  for _, q in pairs(lateCells) do
    local dx = math.max(q[1] - p.x, 0, p.x - (q[1] + c))
    local dy = math.max(q[2] - p.y, 0, p.y - (q[2] + c))
    local d = dx * dx + dy * dy
    if d < best then best = d end
  end
  return math.sqrt(best)
end
M._lateGap = lateGap
-- Pure: are late colliders dist m from the car due now (speed v m/s)?
function M.lateDue(dist, v)
  return dist ~= nil and dist <= M.hardReach(v)
end
-- Are late colliders due for the player's car now? (update's urgent test) / every one gone (a rebuild made them solid)
function M.lateUrgent() return lateN > 0 and M.lateDue(lateGap(), lastSpeed) end
function M.clearLate() lateCells, lateN = {}, 0 end
-- The distance (m) from p (default: the car) to the nearest of those boxes (nil: none; 0: no car). (cutoff: unused)
extGap = function(_, p)
  if #extBoxes == 0 then return nil end
  p = p or playerNow()
  if not p then return 0 end
  local best = math.huge
  for _, b in ipairs(extBoxes) do
    local d = M.boxGap2(b, p.x, p.y)
    if d < best then best = d end
  end
  return best
end
-- Pure: are another module's colliders made dist m from the car due now (speed v m/s, sinceMs since the last rebuild)?
function M.extDue(dist, v, sinceMs)
  if not dist or dist > M.needReach(v) then return false end
  return dist <= M.hardReach(v) or (sinceMs or 0) >= M.NEED_GAP_S * 1000
end

-- Collision rebuilds so far (be:reloadCollision, ours or the terrain commit's): what was made before one collides from
-- the frame after it (terrainpatch.groundReady).
function M.reloads() return reloads end

-- The road chunks and sidewalk / road meshes waiting, without status()'s walk over every tile (core's hitch lines and
-- the loading line).
function M.queued() return #createQ + #walkQ end

function M.hasWork() return #createQ > 0 or #deleteQ > 0 or #walkQ > 0 or #farQ > 0 or collisionDirty end


-- Somebody else just ran be:reloadCollision() (the terrain commit): the sidewalks made so far collide.
function M.collisionRebuilt()
  require('beamngEarth/perfsummary').note('collision')     -- (a slow frame's context in the anonymous summary)
  logReload('commit')
  -- that rebuild already made them solid: one held now leaves the physics at the next one
  local removed = noteNewColliders()
  lastReloadAt, reloads = now(), reloads + 1
  collisionDirty, deletesDirty, sinceReload, extBoxes = removed > 0, false, stopwatch.new(), {}
  M.clearLate()
  -- (a generation swap committed in this frame, before the terrain's own rebuild: its skins' collision is in it)
  if swapState and swapState.committed and not swapState.reloaded then swapState.reloaded, swapState.frames = true, 0 end
  if swapBack and not swapBack.reloaded then swapBack.reloaded, swapBack.frames = true, 0 end
end

-- Every road removed now (setting off, mod unload).
-- Server hello.prewarm: a tiny shape listing every material the server's shapes use, loaded once when it connects
-- (server/prewarm.py): a material's first shape in a session set it up (a tunnel's first tile 65 ms, later ones ~2 ms),
-- now while the level starts. Kept far below the map (one per path; nil: an older server, nothing).
prewarmNow = function()
  local path = prewarmWant
  -- (the hello comes at the main menu, before the level's objects and with the roads off outside our level)
  if not path or not M.enabled or not scenetree.MissionGroup then return end
  prewarmWant = nil
  if path == prewarmPath and prewarmId and scenetree.findObjectById(prewarmId) then return end   -- (made already)
  for _, old in pairs({ prewarmId or false, prewarmXId or false }) do
    local o = old and scenetree.findObjectById(old)
    if o then o:delete() end
  end
  prewarmId, prewarmXId = nil, nil
  loadMaterials()
  local t = stopwatch.new()
  local ok, id = pcall(createWalk, { shape = path, pos = { 0, 0, -5000 } }, false)
  if not ok then lastError = tostring(id); return end
  prewarmId, prewarmPath = id, path
  -- a road mesh with a dirt or gravel strip carries a second uv and a colour (server roadmesh.write): its materials'
  -- instances for that vertex format, set up now too
  local xpath = path:gsub('prewarm%.cdae$', 'prewarm_x.cdae')
  if xpath ~= path and FS:fileExists(xpath) then
    local okx, idx = pcall(createWalk, { shape = xpath, pos = { 0, 0, -5000 } }, false)
    if okx then prewarmXId = idx else lastError = tostring(idx) end
  end
  log('I', 'beamngEarth', string.format('roads: materials prewarmed in %.0f ms (%s)', t(), path))
end

function M.prewarm(path)
  if type(path) ~= 'string' then return false end
  prewarmWant = path
  prewarmNow()
  return true
end

function M.clear()
  M.swapCancel()            -- (a generation swap's tiles and parts go with everything else)
  for key in pairs(tiles) do dropTile(key) end
  M._dropRetiring()         -- (everything goes now: no hand-over)
  railparts.clear()
  M.railplace.clear()
  speedtraps.clear()
  for key, f in pairs(far) do
    if f.geo then M.dropFarGeo(key) end
    if f.id then retireFar(f.id) end
    slotDrop(f.slot)
  end
  far, farQ = {}, {}
  createQ, held, newColliders = {}, {}, {}
  for _, id in ipairs(deleteQ) do
    local o = scenetree.findObjectById(id)
    if o then
      if isCollider(o) then markDirty('clear') end
      o:delete()
    end
    slotObjGone(id)
  end
  M._resetBuildings()
  deleteQ = {}
  walkQ, parked = {}, {}
  if collisionDirty then be:reloadCollision(); M.collisionRebuilt() end
end

-- The level ended: its objects are gone with it.
function M.reset()
  M._resetBuildings()
  M._contentObjs = {}
  M.swapCancel()            -- (a generation swap's tiles and parts go with the level)
  for _, t in pairs(tiles) do sea.release(t.waterguard) end
  for _, token in pairs(objectWater) do sea.release(token) end
  for _, r in ipairs(waterReleases) do sea.release(r[1]) end
  objectWater, waterReleases, waterReloads = {}, {}, reloads
  -- (the level took the objects: every slot goes)
  for _, t in pairs(tiles) do for _, sl in pairs(t.slots or {}) do slotsGone[#slotsGone + 1] = { sl[1], sl[2], sl[3] } end end
  for _, f in pairs(far) do
    if f.slot then slotsGone[#slotsGone + 1] = { f.slot[1], f.slot[2], f.slot[3] } end
    for _, p in pairs(f.parts or {}) do
      if p.slot then slotsGone[#slotsGone + 1] = { p.slot[1], p.slot[2], p.slot[3] } end
    end
  end
  for n, d in pairs(slotDropped) do slotsGone[#slotsGone + 1] = { n, d[1], d[2] } end
  objSlot, slotLive, slotDropped = {}, {}, {}
  if M._cliffEdge then M._cliffEdge.reset() end
  M._dropRetiring()         -- (their objects went with the level: the delete queue is emptied below)
  tiles, createQ, deleteQ, walkQ, anchorId, loadedMaterials = {}, {}, {}, {}, nil, false
  M.townBrickLoaded = false
  railparts.clear()
  M.railplace.clear()
  far, farQ, farSeen = {}, {}, {}
  held, parked, newColliders, swapQuiet = {}, {}, {}, nil     -- (walkQ entries of objects gone with the level)
  collisionDirty, deletesDirty, dirtyAt, extBoxes, farDeletes = false, false, {}, {}, {}
  M.clearLate()
  behindState.dir, behindState.slowMs, behindState.x = nil, 0, nil
end

-- On / off (the settings page, through core.setRoadsEnabled, which asks the server for the tiles
-- again when switched back on). Returns true if it was off and is on now.
function M.setEnabled(on)
  local was = M.enabled
  M.enabled = on and true or false
  if not M.enabled then M.clear() end
  return M.enabled and not was
end

-- The highway signs on / off (the settings page's highwaySigns, through core.setHighwaySigns): only the sign objects
-- go or come back (from each tile's signData); the roads, their colliders and the held shape slots stay. Returns true
-- if it changed.
function M.setSignsEnabled(on)
  on = on and true or false
  if M.signsEnabled == on then return false end
  M.signsEnabled = on
  local keep = {}
  for _, q in ipairs(walkQ) do if not streamedSignParts[q.what] then keep[#keep + 1] = q end end
  walkQ = keep
  for key, t in pairs(tiles) do
    for _, what in ipairs(M.SIGN_WHATS) do
      if t[what] then deleteQ[#deleteQ + 1] = t[what]; t[what] = nil end
      local sign = t.signData and t.signData[what]
      if on and M.enabled and not t.ghost and sign then
        walkQ[#walkQ + 1] = { key = key, walk = sign, what = what, tile = t, renderOnly = true }
      end
    end
  end
  return true
end

-- The state of the road tiles along a line (tools: how far ahead of a fast car its tiles are ready). From (x, y)
-- along the unit direction (hx, hy) to dist m, every 32 m: { d, key, arrived (ms ago or false), road (its road mesh
-- made), col ('none': no colliders, 'parked' / 'made' / 'solid': made before the last collision rebuild) }.
function M.ahead(x, y, hx, hy, dist)
  local out, seen, n, tnow = {}, {}, M.TILE_M, now()
  for d = 0, dist, 32 do
    local px, py = x + hx * d, y + hy * d
    local sq = math.floor(px / n) .. '_' .. math.floor(py / n)
    local tkey = tileKey(anchorId, sq)
    if M.geo then sq = M.geoKeyAt(px, py) or sq; tkey = geoKey(sq) end
    if not seen[sq] then
      seen[sq] = true
      local t = tiles[tkey]
      local e = { d = d, key = sq, arrived = t and math.floor(tnow - (t.at or tnow)) or false }
      if t then
        e.road = t.road ~= nil or (t.queued or 0) <= 0
        e.bld = t.bld ~= nil                    -- (a tile without buildings never has one)
        e.walk = t.walk ~= nil
        for _, q in ipairs(walkQ) do              -- (a sidewalk / kerb import still queued: the walk lead)
          if q.key == tkey then e.walkWait = true; break end
        end
        local want, made, solid = 0, 0, 0
        for what in pairs(t.colWant or {}) do
          want = want + 1
          if t[what] then
            made = made + 1
            if (t.colAt and t.colAt[what] or tnow) < lastReloadAt then solid = solid + 1 end
          end
        end
        e.col = want == 0 and 'none' or (solid == want and 'solid') or (made == want and 'made') or 'parked'
        if e.col == 'parked' then       -- where each missing collider waits: walk (the import queue), parked (not near
          e.miss = {}                   -- enough yet), held (the car in its box), none (no entry: dropped)
          for what in pairs(t.colWant or {}) do
            if not t[what] then e.miss[what] = 'none' end
          end
          for _, set in ipairs({ { walkQ, 'walk' }, { parked, 'parked' }, { held, 'held' } }) do
            for _, q in ipairs(set[1]) do
              if q.key == tkey and e.miss[q.what] then e.miss[q.what] = set[2] end
            end
          end
        end
      end
      -- the tree tile there (trees.lua, geotiles only): not arrived or still being placed (the tree lead)
      if M.geo then
        local T = package.loaded['beamngEarth/trees']
        local all = T and T.debugTiles and T.debugTiles()
        local tt = type(all) == 'table' and all['g:' .. tostring(sq)] or nil
        e.trees = tt ~= nil and not tt.pending
      end
      out[#out + 1] = e
    end
  end
  return out
end

-- The deck guard's question (deckguard.lua): has the road tile at (x, y) of the current anchor come? 'missing' (and the
-- tile's key: a geotile's as the server names it) while no tile is there yet; else 'ready', whether its deck collider is
-- made or not (a tile that came has its deck queued, made by the urgent imports and turned solid by the NEED rebuilds
-- before the car reaches it, this module's own job), or it has no deck there at all (the server built none). Roads
-- off: 'ready' (no deck ever comes).
function M.noteRampCollider(t, id)
  if t.oldSkin and t.oldSkin.modelRampCol == t.modelRampSolid and t.modelRampReload
      and reloads >= t.modelRampReload then
    t.previousRamp = { id = t.modelRampSolid, reload = t.modelRampReload }
  end
  t.modelRampSolid, t.modelRampReload = id, reloads + 1
end

function M.modelBridgePending(t)
  local solid = t.modelRampSolid
  local ready = solid and t.modelRampReload and reloads >= t.modelRampReload and
    (solid == t.modelRampCol or (t.oldSkin and solid == t.oldSkin.modelRampCol))
  local previous = t.previousRamp
  local oldReady = previous and t.oldSkin and t.oldSkin.modelRampCol == previous.id and reloads >= previous.reload
  return t.data and t.data.bridgeInputsHash and not (ready or oldReady)
end

function M.deckAt(x, y)
  if not M.enabled then return 'ready' end
  if M.geo then
    local k = M.geoKeyAt(x, y)
    if not k then return 'ready' end
    local t = tiles[geoKey(k)]
    if not t or M.modelBridgePending(t) then return 'missing', k end
    return 'ready'
  end
  if not anchorId then return 'ready' end
  local sq = math.floor(x / M.TILE_M) .. '_' .. math.floor(y / M.TILE_M)
  local t = tiles[tileKey(anchorId, sq)]
  if not t or t.ghost or M.modelBridgePending(t) then return 'missing', sq end
  return 'ready'
end

-- The road tiles as a grid for the deck guard's walk along a span (deckguard.lua scanSpan: every tile the span's line
-- crosses, not points on it): xy(x, y) -> the fractional cell of the current anchor's world point (a geotile's Web-
-- Mercator x, y at geotile.Z; an anchor tile's x / TILE_M, y / TILE_M), at(ix, iy) -> deckAt's answer for that tile.
local function mercFrac(lat, lon)
  local n = 2 ^ geotile.Z
  local la = math.max(-geotile.MAX_LAT, math.min(geotile.MAX_LAT, lat)) * math.pi / 180.0
  return (lon + 180.0) / 360.0 * n, (1.0 - math.log(math.tan(la) + 1.0 / math.cos(la)) / math.pi) / 2.0 * n
end
M.deckGrid = {
  xy = function(x, y)
    if M.geo then
      local a = anchorObj
      if not a then return x / M.TILE_M, y / M.TILE_M end
      return mercFrac(a:worldToGeodetic(x, y, 0))
    end
    return x / M.TILE_M, y / M.TILE_M
  end,
  at = function(ix, iy)
    if not M.enabled then return 'ready' end
    if M.geo then
      if not anchorObj then return 'ready' end
      local k = geotile.key(ix, iy)
      local t = tiles[geoKey(k)]
      if not t or M.modelBridgePending(t) then return 'missing', k end
      return 'ready'
    end
    if not anchorId then return 'ready' end
    local sq = ix .. '_' .. iy
    local t = tiles[tileKey(anchorId, sq)]
    if not t or t.ghost or M.modelBridgePending(t) then return 'missing', sq end
    return 'ready'
  end,
}

-- The server's hello: road tiles as geotiles (hello.roadGeo == M.ROAD_GEO) or the anchor's.
function M.setGeo(on) M.geo = on and true or false end

-- A new server session (core.lua hello: a restarted server, its anchor ids from 1 again): every anchor tile goes (as
-- M.clear: they belonged to the old session), the geotiles stay as orphans: one the new session sends again with the
-- same content hash (h) keeps its objects (onGeoTile), the others go once ORPHAN_FAR_M away or after ORPHAN_MAX_S
-- (releaseOrphans). Their skins are no anchor's now (the new session's come with their content).
M.ORPHAN_MAX_S = 120
M.ORPHAN_FAR_M = 960
local orphanSince = nil
function M.newSession()
  if not M.geo and not M.farGeo then return M.clear() end      -- (anchor tiles only: all of them go)
  local any = false
  for key, t in pairs(tiles) do
    if t.geo and M.geo then
      t.orphan = true
      if t.skin then t.skin.anchor = -1 end
      any = true
    else
      dropTile(key)
    end
  end
  -- (the far geotiles stay as orphans too: the new session's same content (h) keeps them, the rest go after
  -- FAR_GEO_ORPHAN_S)
  local keepFar, keepSeen = {}, {}
  for key, f in pairs(far) do
    if f.geo and M.farGeo then
      f.orphan = true
      keepFar[key] = f
      if farSeen[key] then keepSeen[key] = true end
      any = true
    else
      if f.id then retireFar(f.id) end
      slotDrop(f.slot)
      if f.geo then
        farGeoLamps(f, false)
        for _, p in pairs(f.parts) do
          if p.id then retireFar(p.id) end
          slotDrop(p.slot)
        end
      end
    end
  end
  far, farSeen = keepFar, keepSeen
  local fq = {}
  for _, k in ipairs(farQ) do if far[k:match('^(.-)#') or k] then fq[#fq + 1] = k end end
  farQ = fq
  createQ, held, newColliders = {}, {}, {}
  local keep = {}
  for _, q in ipairs(walkQ) do if tiles[q.key] and not q.skin then keep[#keep + 1] = q end end
  walkQ = keep
  orphanSince = any and stopwatch.new() or nil
  markDirty('orphan')
end
local function releaseOrphans(player)
  if not orphanSince then return end
  local all = orphanSince() > M.ORPHAN_MAX_S * 1000
  local left = false
  for key, f in pairs(far) do
    if f.orphan then
      if orphanSince() > M.FAR_GEO_ORPHAN_S * 1000 then M.dropFarGeo(key) else left = true end
    end
  end
  for key, t in pairs(tiles) do
    if t.orphan then
      local far_ = player and t.cx and M.boxGap(player.x, player.y, t.cx, t.cy, M.TILE_M / 2) > M.ORPHAN_FAR_M
      if all or far_ then dropTile(key); markDirty('orphan') else left = true end
    end
  end
  if not left then orphanSince = nil end
end
M._releaseOrphans = releaseOrphans

-- The sign tiles shown (diagnostics): how many, and the farthest one's centre from (x, y) in m.
function M.signTiles(x, y)
  local n, far = 0, 0
  for _, t in pairs(tiles) do
    if t.signOnly and not t.ghost and t.cx then
      n = n + 1
      far = math.max(far, math.sqrt((t.cx - x) ^ 2 + (t.cy - y) ^ 2))
    end
  end
  return n, far
end

-- The server session folders the road tiles' and the far geotiles' objects are made from (their parts', exact
-- variants' and far parts' shapes): claimed with the far field's (core.lua hello / pose `sessions`), so a restarted
-- server keeps an earlier run's folder while a tile it sent again unchanged still shows its files. Only the far
-- field's were claimed: the kept road tiles' folder went 10 minutes after a server restart, their buildings with it
-- (the Stelvio's summit, 2026-10-31).
-- (each path's folder memoised: it runs on every pose, farfield.heldSessions; cleared past HELD_MEMO_MAX paths)
local HELD_MEMO_MAX = 20000
local heldMemo, heldMemoN = {}, 0
function M.heldSessions()
  local ff = require('beamngEarth/farfield')
  local set = {}
  local function add(sh)
    if type(sh) ~= 'string' then return end
    local f = heldMemo[sh]
    if f == nil then
      f = ff.folderOf(sh) or false
      if heldMemoN >= HELD_MEMO_MAX then heldMemo, heldMemoN = {}, 0 end
      heldMemo[sh], heldMemoN = f, heldMemoN + 1
    end
    if f then set[f] = true end
  end
  for _, t in pairs(tiles) do
    for _, p in pairs(t.parts or {}) do if type(p) == 'table' then add(p.shape) end end
    for _, sh in pairs(t.exactShape or {}) do add(sh) end
  end
  for _, f in pairs(far) do
    if f.shape then add(f.shape) end
    for _, p in pairs(f.parts or {}) do if type(p) == 'table' then add(p.shape) end end
  end
  local out = {}
  for f in pairs(set) do out[#out + 1] = f end
  table.sort(out)
  return out
end

-- Every server session folder the scene's objects still use (core.lua hello / pose `sessions`): the far field's and
-- the road tiles' (heldSessions)
function M.allHeldSessions()
  local out, seen = {}, {}
  for _, list in ipairs({ require('beamngEarth/farfield').heldSessions(), M.heldSessions() }) do
    for _, f in ipairs(list) do if not seen[f] then seen[f] = true; out[#out + 1] = f end end
  end
  table.sort(out)
  return out
end

-- keepup.lua (a debug recorder): what geotile gkey shows now ({ tile, skin, road, walkWant, walk, signsWant, signs,
-- props }), its old skin's meshes counting as shown (kept until the new ones are made).
function M.keepupTile(gkey)
  local t = tiles[geoKey(gkey)]
  if not t then return {} end
  local old = t.oldSkin or {}
  return { tile = true, skin = t.skin ~= nil, road = t.road ~= nil or old.road ~= nil or #(t.objs or {}) > 0,
    walkWant = t.skin ~= nil and t.skin.walk ~= nil, walk = t.walk ~= nil or old.walk ~= nil,
    signsWant = t.parts ~= nil and t.parts.signs ~= nil, signs = t.signs ~= nil, props = t.props == true }
end
-- ... and every geotile part made now ({ what, gkey }: shown before a recording starts)
function M.keepupSeen()
  local out = {}
  for _, t in pairs(tiles) do
    if t.geo then
      for _, list in ipairs({ M.SKIN_WHATS, M.CONTENT_WHATS }) do
        for _, what in ipairs(list) do
          if t[what] or (what == 'road' and #(t.objs or {}) > 0) then out[#out + 1] = { what = what, gkey = tostring(t.gkey) } end
        end
      end
    end
  end
  return out
end

function M.status()
  local nt, no, nw, nr, nd, nb, ngForest, ngRows = 0, 0, 0, 0, 0, 0, 0, 0
  for _, t in pairs(tiles) do
    nt = nt + 1; no = no + #t.objs
    if t.walk then nw = nw + 1 end
    if t.road then nr = nr + 1 end
    if t.deck then nd = nd + 1 end
    if t.bld then nb = nb + 1 end
    if t.guardrails then ngForest = ngForest + 1; ngRows = ngRows + (t.guardrailRows or 0) end
  end
  local nf, ngf, ngShown = 0, 0, 0
  for _, f in pairs(far) do
    if f.id and not f.hidden then nf = nf + 1 end
    if f.geo then
      ngf = ngf + 1
      for _, p in pairs(f.parts) do if p.id and not p.hidden then nf, ngShown = nf + 1, ngShown + 1 end end
    end
  end
  return { enabled = M.enabled, tiles = nt, roads = no, queued = #createQ, deleting = #deleteQ, anchor = anchorId,
    walks = nw, roadMeshes = nr, decks = nd, buildings = nb, guardrailForestTiles = ngForest,
    guardrailForestRows = ngRows, farBuildings = nf, walksQueued = #walkQ, solidAround = M.solidAround or 0,
    urgentWalks = M.urgentWalks or 0, quietS = sinceChange() / 1000, error = lastError, units = unitStats, unitLog = unitLog,
    geo = M.geo or false, geoStats = M.geoStats, farGeo = M.farGeo or false, farGeoTiles = ngf,
    farGeoShown = ngShown }
end

-- The scene round the car for the anonymous performance reports (perfsummary.lua): the loaded road tiles (those within
-- the send distance) with their buildings and mean footprint share. No place: counts only.
-- (tiles built before their counts were sent have none: the known ones' total scaled to all; none known: nil)
function M.scene()
  local n, known, nb, cover = 0, 0, 0, 0
  for _, t in pairs(tiles) do
    if t.geo and not t.orphan then
      n = n + 1
      if t.sceneN then
        known = known + 1
        nb = nb + t.sceneN
        cover = cover + (t.sceneCover or 0)
      end
    end
  end
  if known == 0 then return { tiles = n } end
  return { tiles = n, buildings = math.floor(nb * n / known + 0.5), cover = cover / known }
end

local okSweep, swept = pcall(M.sweep)
if okSweep and swept > 0 then log('W', 'beamngEarth', 'roads: deleted ' .. swept .. ' road objects left by a previous Lua state') end

return M
