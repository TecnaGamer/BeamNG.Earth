-- Trees, bushes and rocks from the server's vegetation tiles (server/vegetation.py, --trees on; the user,
-- 2026-10-13: "trees, rocks and other decoration"). Each tile file lists items
-- {group, x, y, z, yaw, scale, height, rank} in the anchor frame; they become Forest items of stock
-- East Coast USA shapes (they have LODs, billboards and collision meshes), the variant nearest the
-- item's height, scaled to it. A tile shows the items whose fixed rank is under its distance's threshold
-- (ROADMAP "deterministic generation": a level shows the same trees, thinned), made and removed a few
-- hundred per frame (~19 us each, 2026-10-13 probe).
local M = {}
local vienna = require('beamngEarth/vienna_convention_speed_signs')
local geotile = require('beamngEarth/geotile')
local clifftalus = require('beamngEarth/clifftalus')
-- Geotiles (server --geo-tiles on, hello.geoTiles): a tile keyed 'g17_x_y' holds its items in its own frame (msg.frame,
-- msg.pivot); it belongs to no anchor. Its items are made where its placement into the current anchor puts them
-- (geotile.placement); at a rebase its Forest takes the move from the old placement to the new one (rendering at once,
-- nothing made again) and the server sends nothing again. A Forest's transform moves only the drawing, not the
-- collision (probe 2026-10-17), so a moved tile that must collide (within SOLID_M) has its items made again at the
-- new placement first (flush), and only those: the far ones never collide.
M.geoMoved, M.geoFlushed = 0, 0
local townsigns = require('beamngEarth/townsigns')      -- the town signs' faces (their groups come with the tiles)

M.PER_FRAME = 250       -- items made or removed per frame at most
M.ROWS_PER_FRAME = 12000 -- rows of changing tiles looked at per frame at most (Lua time: 30000 averaged 2.5 ms)
-- 2026-10-14: was { 300, 1 }, { 550, 0.5 }, { 900, 0.25 }, { 1e9, 0.12 }; the engine already draws far trees as
-- billboards (their LODs), so our extra thinning made far forest sparse. Columbia: 48k -> 78k items, no frame cost seen.
M.RINGS = { { 300, 1.0 }, { 700, 0.6 }, { 1500, 0.35 }, { 2500, 0.2 }, { 4000, 0.12 }, { 1e9, 0.07 } }
-- (2026-11-19) the far forest ring (server vegfar.py: the stock far clumps from the tree tiles' reach to past the
-- skyline, ranks under 0.2, drawn as their imposters there): fewer of them beyond 2.5 km and 4 km (the rings above)
M.VEG_FAR = 1   -- tile distance (m): the rank shown below
-- ... and at most this many items a tile (the lowest ranks: the hashed ranks thin it evenly). Dense forest has 10-20k
-- a tile: Bodø's 145 tiles made 1.66 M items (GitHub #66: 28 fps standing on a Steam Deck, 23 ms of each frame waiting
-- on the GPU, and the engine's tick hitched at every tile change while driving: 19.8 fps over a drive, 38.4 with trees
-- off; 2026-10-20). Cities and farmland stay under it (Columbia: ~540 a tile).
M.TILE_CAP = { { 300, 6000 }, { 700, 2400 }, { 1500, 900 }, { 1e9, 400 } }
-- Far clumps (server vegetation.CLUMP_OF; GitHub #1074: "trees cost too much"): a tile beyond CLUMP_M shows the clump
-- items of its forest squares (FAR_ONLY groups: one stock forest-filler shape for 4-8 trees) instead of the trees they
-- stand for (rows whose scale is negative), which show only within it. A tile's distance is to its nearest point
-- (boxDist): a tile 200 m off holds trees out to ~500 m, and a 20 m tree is drawn as its imposter beyond ~230 m
-- anyway; within SOLID_M (the colliding trees round the car) every tree is its own. Scaled with the tree distance and
-- density settings (rescale: QUALITY_LEVELS' clump).
M.CLUMP_M = 200
M.FAR_ONLY = { conifer_clump = true, deciduous_clump = true, oak_west_clump = true, mediterranean_clump = true,
  eucalyptus_clump = true, birch_clump = true, oak_clump = true, beech_clump = true }
-- small props only near the player (2026-10-14, Fells Point at street level: ~10 ms a frame for the Forest
-- with a door on every house out to 300 m): the tile distance (m) beyond which a group is not shown
-- (2026-11-19: the rocks, 0.1-2 m and most shipping no imposter, to 250 m, was 400: a 2 m boulder ~6 px there)
-- rocks only over the fine ground (farfield.NEAR_RADII: L0 within 400 m): beyond it the coarser tiles round off the
-- ridges and a rock placed on the real ground floated over the drawn one (Stelvio pass, the user's report 2026-10-17)
M.GROUP_MAX_M = { tuft = 80, fern = 200, shrub = 250, desert_shrub = 160, rock = 250, desert_rock = 250, slope_rock = 400, cliff = 1500, pylon = 1500, hvpole = 1000, gantry = 800, sub_breaker = 400, sub_mast = 1000, sub_support = 300,
  sub_transformer = 500, sub_fence = 200, lamplens = 800, high_mast_light = 800, fr_lantern_light = 800, fr_wood_pole = 800, eu_wood_pole = 800, fr_lantern = 500, fr_j1 = 300, fr_j3 = 300, fr_j6 = 300, fr_j4_l = 400, fr_j4_r = 400, fr_signpost = 500, lampglow = 6000, rrcross = 300, rrcross_eu = 300, rrflash = 400,
  rrflash_eu = 400, rrgate = 400, rrgate_l = 400, rrgate_eu = 400, rrgate_eu_l = 400, rrbuffer = 400, rrwalk = 250, catmast = 700, catmast_eu = 700, catpost = 700, catpost_eu = 700, door = 120, hydrant = 200, bin = 200, bench = 200, bench_metal = 200, polelamp = 400,
  stop = 300, giveway = 300, signal = 500, signal_left = 500, fence = 150, wallsign_logistics = 800, wallsign_rentabox = 800, wallsign_lemon = 800, wallsign_turboburger = 500,
  speed30 = 300, speed40 = 300, speed50 = 300, speed60 = 300, speed70 = 300, guardrail = 4000, guardrail_start = 4000, guardrail_end = 4000,
  guardrail_back = 4000, guardrail_back_start = 4000, guardrail_back_end = 4000 }
-- The caps the readers use (the row pass, addTile's quick-reject radius, the band list, keepupMissing): the setting
-- propDistance (tq383 stage 1, opt-in, not in a preset). At 'normal' this IS GROUP_MAX_M (the same table: no added
-- work); at 'far' / 'farther' a table setPropDistance fills once, reading through to GROUP_MAX_M (__index) for every
-- group it does not scale. Writers (townsigns.lua, the Vienna signs, the cliff talus) keep writing GROUP_MAX_M.
M.capsNow = M.GROUP_MAX_M
M.propDistance = 'normal'
-- The caps above are for a car at rest. At speed (PROP_LEAD_MIN_MS and over) the furniture and guard-rail tiles ahead
-- of the car count PROP_LEAD_S seconds of driving nearer (PROP_LEAD_MAX_M at most) for them: a door's 120 m is 2.4 s at
-- 110 mph (keep-up measure, 2026-11-13, tools/keepup.py). 0: off.
M.PROP_LEAD_S = 4
M.PROP_LEAD_MIN_MS = 12
M.PROP_LEAD_MAX_M = 400
M.FOREST_NAME = 'bngEarthForest'      -- a prefix: small Forests from a pool ('bngEarthForest_<n>')
-- A small Forest per tile, from a pool (2026-10-15, 100 mph drives: one shared Forest with ~240k items made and ~220k
-- removed over a session made frames with any tree change cost ~100 ms in the engine's tick, and a fresh game ran the
-- same drive at 71 fps instead of 30-42). A dropped tile's items are removed (cheap in its small Forest) and the empty
-- Forest goes back to the pool: deleting a Forest whose items are in the physics' static collision hung the game.
-- Only tiles this near the player get colliding items (their trees, rocks and street furniture), the rest are made of
-- item types that never collide, a tile's items re-made when it crosses (back beyond SOLID_M + SOLID_HYST_M).
-- Solid items made ask for a collision rebuild (roads.lua, throttled): a Forest item collides only after
-- be:reloadCollision, and where no road tile arrives (the Sahara's rocks, 2026-10-14) none came at all.
-- 2026-10-15 probes: with ~150k trees all colliding, a frame changing 10 items cost the engine's tick ~124 ms, ~68 ms
-- when the changed items' type did not collide: much of a Forest change's cost grew with the colliding items.
M.SOLID_M = 200       -- (was 300 + 100: up to ~20k solid trees in a forest, and every terrain block move rebuilt all their
                      -- collision, a ~30 ms physics frame; 200 + 50 is still 5 s ahead at 100 mph, 2026-10-15)
M.SOLID_HYST_M = 50
-- ... and within a near tile only the items within reachRadius of the car collide, each by its own distance (REACH,
-- 2026-11-22): a tile counted near by its nearest point made all its items solid, out to ~560 m from the car (3 x 3 to
-- 4 x 4 tiles round it). The guarantee stays: every item within SOLID_M (SOLID_LEAD_S of driving at speed) collides,
-- as every item of a tile within SOLID_M did; the overshoot of the tiles' squares goes. An item stays solid to
-- reachRadius + REACH_HYST_M, and none behind the moving car by its own position (BEHIND_M, BEHIND_HYST_M). A near
-- tile's rows are looked at again once the car moved REACH_STEP_M (REACH_STEP_S of driving at speed), the radius
-- changed that much or the kept heading turned. Items made solid within CLOSE_M or roads.needReach are sent in a box
-- (due by the NEED rule); those farther out to roads.requestLate (due only once the car is within roads.hardReach of
-- one, ~3 s off, if no rebuild came before), as a rebuild without a deadline may wait ROLL_DEFER_S
-- while the car rolls (on open ground at 15 m/s the tile rule's first rebuild after a tree turned solid came 43 m
-- before it). A NEED-rule box for every one (due within needReach) made 64 rebuilds instead of 22 on a 4.5 min
-- Baltimore drive at ~30 mph (Windows, in-game probe 2026-11-22), each a 100-170 ms stall there while streaming.
-- Tiles solid for another player's car keep every item solid (SOLID_M, as before).
-- Measured 2026-11-22 (in-game probe, ~/bnge-tests/treecol): a reload's physics build is ~0.19 ms per 1,000 collision
-- triangles on a Steam Deck, ~0.05 on the Windows test PC; a stock tree has 19-90. Baltimore downtown: ~460 solid
-- items (~11k triangles, ~0.3 ms of a 7 ms Windows build); Green Ridge forest (Deck, car standing): 3,181 solid items,
-- 152k triangles, 21 ms a rebuild -> REACH 1,857, 85k, 13-15 ms.
-- OFF by default (2026-11-22 drives, Baltimore -> Druid Hill Park, ~25-35 mph): REACH cut the solid items 3-4x
-- (Windows median 1,030 -> 260, Deck 612 -> 168) but needs the late points to stay safe, and they made the rebuilds
-- 5.0 -> 8.7 a minute (Windows) / 4.9 -> 8.2 (Deck). In town a rebuild's cost is not the trees (~2 ms of ~20 on the
-- Deck, ~0.3 of ~8 on Windows) and on Windows every rebuild while new shapes load stalls 100-300 ms whatever it holds,
-- so the extra rebuilds cost more than the triangles saved. A dense forest is where it pays (Deck 20 -> 12-15 ms a
-- rebuild): see ~/bnge-tests/treecol and the commit message before switching it on.
M.REACH = false
M.rowsTotal = 0
M.SOLID_LEAD_S = 8
M.REACH_STEP_M = 15
M.REACH_STEP_S = 1.0
M.REACH_HYST_M = 25       -- an item's own hysteresis (the rescan step at least)
M.REACH_BEHIND = true     -- none behind the moving car by its own position (BEHIND_M); false: the tiles' rule only
M.REACH_DIR_COS = 0.94     -- ... or the kept heading turned ~20 degrees (or came or went)
-- The radius (m) within which an item collides with the car at speed v (m/s): SOLID_M, or SOLID_LEAD_S of driving.
-- (8 s: a rebuild that waits for RELOAD_EVERY_S (roads.lua, 6 s) at speed still comes 2 s before the car does.)
function M.reachRadius(v)
  return math.max(M.SOLID_M, (v or 0) * M.SOLID_LEAD_S)
end
-- ... but not behind a moving car (roads.lua BEHIND, its kept heading): a tile whose near edge is BEHIND_M or more behind
-- it along the heading gets no solid items, and one solid already loses them BEHIND_HYST_M farther (2026-11-14, a Steam
-- Deck 45 mph Fells Point drive: ~800 of ~1,250 solid trees and props were behind the car, a quarter of every
-- collision rebuild's triangles). Solid items made again within roads.needReach of the car (it turned back) rebuild
-- the collision at once (roads.requestCollision with their distance).
M.BEHIND_M = 20
M.BEHIND_HYST_M = 30
-- An item made solid within CLOSE_M of the car (a pass behind on a slow machine), anywhere in a tile BEHIND had kept
-- from solid while within SOLID_M (the car turned back to it), or in a tile solid only for another player's car (its
-- focus; roads.focusDue measures from that car), is sent to roads.requestCollision in a box: due by the
-- car's distance to it as it drives (the roads' NEED rule). Those made solid farther out (a tile coming within SOLID_M
-- ahead) ride the next rebuild, as before: a deadline for each of them doubled a Steam Deck drive's rebuilds (52 against
-- 23-27 in Fells Point at 45 mph).
M.CLOSE_M = 120
M.NO_COLLIDE = { tuft = true, fern = true, fr_j1 = true, fr_j3 = true, fr_j6 = true, shrub = true, desert_shrub = true, door = true, lamplens = true, high_mast_light = true, fr_lantern_light = true, lampglow = true, wallsign_logistics = true, wallsign_rentabox = true,
  wallsign_lemon = true, wallsign_turboburger = true, rooftank = true }
-- The 100 mph stutter (2026-10-15 probes): a frame that adds or removes Forest items costs the engine's tick ~0.5 us
-- for every item in the level of each SHAPE touched (whatever its item type or Forest), so a frame making 300 items of
-- ~20 shapes among ~130k items cost ~100 ms. A frame touches shapes whose items add up to SHAPE_ITEMS_PER_FRAME at most
-- (at least one shape), and bushes (half of all items, one shape alone 34k) show near the player only.
M.SHAPE_ITEMS_PER_FRAME = 4000
-- A tree frame's Lua time (checked after every item made or removed, and every CHECK_ROWS rows looked at): the item
-- budget alone let frames run 30-180 ms when their items' shapes loaded for the first time or new Forests were made
-- (2026-10-26, a Fells Point drive: 119 tree frames of 8 ms or more, 24.8 ms on average, two thirds of it
-- making Forests). More while the world loads (core: the governor's loading mode, a teleport or the car standing), none
-- in the governor's heavy frames.
M.FRAME_MS = 4.0          -- (2.5 for an evening, 2026-10-29: no steadier game time, and the trees, poles and
                          -- signs fell 2,000+ items behind at 70-120 mph, their collision late)
M.LOADING_FRAME_MS = 12.0
-- A plain stop (the car under 1 m/s for 3 s, no cover): a backlog of tiles took 8-10 ms of tree passes every few seconds
-- at 12 ms (48 fps on a 7900 XTX); this middle budget instead, and FRAME_MS when the frame before ran past
-- STOP_SLOW_FRAME_MS (core.lua). The 12 ms stay for the real covers: a teleport, the level's start, the loading screen.
M.STOP_FRAME_MS = 6.0
M.STOP_SLOW_FRAME_MS = 16.0
-- ... and NEAR_URGENT_MS (0: off) in a pass whose nearest tile with work left is within NEAR_URGENT_M of the car (or
-- the camera): a warm 110 mph Manhattan drive had trees, lamps and furniture within 50 m of the car still waiting in
-- pending passes (keep-up measure 2026-11-13, tools/keepup.py)
M.NEAR_URGENT_MS = 8
M.NEAR_URGENT_M = 150
local CHECK_ROWS = 256
-- Registering a new Forest costs ~9 ms (in-game 2026-10-26: 8-10 ms each, named or not, whatever its data file), and
-- the tiles that came at once made several in one frame: FORESTS_PER_FRAME at most, and POOL_SPARE kept ready in the
-- pool, made one in a tree frame that changes no item.
M.FORESTS_PER_FRAME = 1
local FOREST_CREATE_MS = 9
M.POOL_SPARE = 4
-- Build the larger pool during the loading cover. A drive through town took ~20 new Forests a minute.
M.POOL_SPARE_CALM = 32
-- ... and POOL_SPARE_DRIVE while driving or stopped (0: none), made at the end of a pass that made no Forest and loaded
-- no new shape even when it changed items: a new tile's first items then wait for no Forest of their own (~9 ms,
-- FORESTS_PER_FRAME) in the pass that reaches them (keep-up measure 2026-11-13, tools/keepup.py)
M.POOL_SPARE_DRIVE = 2
-- The engine tells shapes apart by their path, so a tile's items use one of SHAPE_VARIANTS spellings of each shape's
-- path ('dir/./name', 'dir/././name', ...: the same file, a shape of its own), which splits the big populations (one
-- beech ~7.7k items: a frame touching it cost ~4-9 ms). A variant's first items cost one ~12 ms frame (its load).
M.SHAPE_VARIANTS = 4
-- ... but a spelling past the first only once the shape has SPLIT_ITEMS items in the level for each spelling before it
-- (a tile's row keeps the spelling it got): every spelling is a load of its own in the engine's tick, 10-16 ms each on
-- a Steam Deck (in-game probe 2026-11-13, a used shape spelled anew), and a city's populations never needed them
-- (Fells Point: 137 spellings of 61 shapes for 5,404 items, none over 300 a shape): ~30 frames of 50-400 ms Ticking
-- after each load (game perf report 2026-11-12, #1). A forest's big populations still split (2,000 items: ~1 ms of the
-- tick a frame that touches them).
M.SPLIT_ITEMS = 2000
-- ... but a group whose items are few (props near the player only: GROUP_MAX_M) keeps one spelling: four spellings
-- were four first loads of its shape, 40-130 ms each in the engine's tick on the Windows test PC (Manhattan,
-- 2026-11-03: a new door / hydrant / sign / signal spelling nearly every tree frame). Vegetation, rocks, barriers,
-- fences and lamps keep their variants (their populations reach thousands).
M.ONE_SPELLING = { door = true, hydrant = true, bin = true, bench = true, busshelter = true, billboard = true,
  barn = true, celltower = true, container = true, gantry = true, giveway = true, stop = true, signal = true, signal_left = true,
  picnicgrill = true, picnictable = true, pylon = true, hvpole = true, tollbooth = true, watertower = true, cable = true,
  rrcross = true, rrcross_eu = true, rrflash = true, rrflash_eu = true, rrgate = true, rrgate_eu = true,
  rrgate_eu_l = true, rrgate_l = true, rrbuffer = true, rrwalk = true, catmast = true, catmast_eu = true, catpost = true, catpost_eu = true, sub_breaker = true, sub_fence = true, sub_mast = true, sub_support = true,
  sub_transformer = true, wallsign_lemon = true, wallsign_logistics = true, wallsign_rentabox = true,
  wallsign_turboburger = true, rooftank = true }

local ECA = '/levels/east_coast_usa/art/shapes/'
local WCA = '/levels/west_coast_usa/art/shapes/'
local UT = '/levels/Utah/art/shapes/'
local JV = '/levels/johnson_valley/art/shapes/'
local JRI = '/levels/jungle_rock_island/art/shapes/'
local HIR = '/levels/hirochi_raceway/art/shapes/'
local IT = '/levels/italy/art/shapes/'
local ATT = '/levels/automation_test_track/art/shapes/'
local SIR = '/levels/small_island/art/shapes/rocks/groundcover_rocks/'
-- the stock shapes per group with their measured heights (m; TSStatic world boxes, 2026-10-13/14)
M.CATALOG = {
  -- rock faces along rural road cuts (server roads.cliff_rows: Italy's rock-face kit, as its own cut slopes are made)
  cliff = {
    { IT .. 'rocks/italy_rockface_short_wide', 2.9 }, { IT .. 'rocks/italy_rockface_tall_wide', 13.2 },
  },
  -- boulders sunk into steep graded slopes beside rural roads (server roads.slope_rocks, with the vanilla slopes:
  -- BNE_BATTER=vanilla): Italy's rock-face boulders, as its own steep cuts carry them (heights from the DAEs)
  slope_rock = {
    { IT .. 'rocks/italy_rockface_boulder_4', 1.05 }, { IT .. 'rocks/italy_rockface_boulder_3', 1.77 },
    { IT .. 'rocks/italy_rockface_boulder_2', 2.12 }, { IT .. 'rocks/italy_rockface_boulder_1', 3.12 },
  },
  deciduous = {
    { ECA .. 'trees/trees_oak/tree_oak_sml_a', 8.6 }, { ECA .. 'trees/trees_oak/tree_oak_sml_b', 9.5 },
    { ECA .. 'trees/trees_aspen/tree_aspen_small_a', 8.3 }, { ECA .. 'trees/trees_aspen/tree_aspen_small_c', 9.7 },
    { ECA .. 'trees/trees_beech/tree_beech_small_c', 9.9 },
    -- (no tree_oak_large_a: a veteran oak's swollen trunk, 2.6 m wide at the ground at 13.2 m; scaled to a 20 m forest
    -- tree's top it was a 3-4 m boulder of bark among the trunks, the user's Rogowska 2026-11-20)
    { ECA .. 'trees/trees_oak/tree_oak_large_b', 15.9 }, { ECA .. 'trees/trees_oak/tree_oak_large_c', 15.5 },
    { ECA .. 'trees/trees_oak/tree_oak_forest_a', 15.9 }, { ECA .. 'trees/trees_oak/tree_oak_forest_b', 16.0 },
    { ECA .. 'trees/trees_beech/tree_beech_large_c', 17.4 }, { ECA .. 'trees/trees_aspen/tree_aspen_forest_b', 18.5 },
    { ECA .. 'trees/trees_beech/tree_beech_forest_a', 20.2 }, { ECA .. 'trees/trees_beech/tree_beech_large_b', 21.1 },
    -- (the stock survey 2026-11-15: unused East Coast USA shapes, every one with its imposter and its materials in the
    -- folders MATERIALS loads; heights from the shapes' bounds, to be checked in game): young trees for 5-8 m (a 4 m
    -- tree was an 8.3 m shape at 0.48), and more beeches
    { ECA .. 'trees/trees_aspen/tree_aspen_small_low', 6.05 }, { ECA .. 'trees/trees_beech/tree_beech_bush_e', 6.51 },
    { ECA .. 'trees/trees_beech/tree_beech_bush_d', 7.23 }, { ECA .. 'trees/trees_aspen/tree_aspen_small_b', 8.18 },
    { ECA .. 'trees/trees_aspen/tree_aspen_small_d', 10.37 }, { ECA .. 'trees/trees_beech/tree_beech_small_b', 11.6 },
    { ECA .. 'trees/trees_beech/tree_beech_small_d', 13.32 }, { ECA .. 'trees/trees_beech/tree_beech_forest_b', 21.75 },
  },
  -- low ground plants of a roundabout island's planting (server roundabouts.plant_rows): patches of clover and daisies, ferns
  -- (Hirochi's groundcover shapes, measured 2026-11-10: a patch 2.3 / 1.45 m wide, 0.17 / 0.11 high; ferns 0.62 .. 1.49 high)
  tuft = { { HIR .. 'groundcover/daisies_closetop', 0.11 }, { HIR .. 'groundcover/Clover_closetop', 0.17 } },
  fern = { { HIR .. 'groundcover/lush_ferns_02_a', 0.62 }, { HIR .. 'groundcover/lush_ferns_02_b', 0.75 },
           { HIR .. 'groundcover/lush_ferns_01_a', 1.0 }, { HIR .. 'groundcover/lush_ferns_01_b', 1.49 } },
  conifer = {
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_b', 11.2 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_a', 13.4 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_c', 18.9 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_a', 19.6 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_b', 21.4 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_d', 21.7 },
    { IT .. 'trees/trees_italy/scots_pine', 18.9 },
    -- (the stock survey 2026-11-15) young firs for 5-8 m
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_d', 5.01 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_c', 7.78 },
  },
  shrub = {
    { ECA .. 'trees/ECA_coast_bush/generibush', 1.8 }, { ECA .. 'trees/trees_aspen/tree_aspen_bush_a', 2.2 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_bush_a', 2.7 }, { ECA .. 'trees/trees_oak/tree_oak_bush_c', 3.1 },
    { ECA .. 'trees/trees_beech/tree_beech_bush_b', 3.3 }, { ECA .. 'trees/trees_beech/tree_beech_bush_c', 3.9 },
    { ECA .. 'trees/trees_oak/tree_oak_bush_b', 4.1 },
    -- (the stock survey 2026-11-15) low bushes for 1-2.5 m (only generibush before)
    { ECA .. 'trees/trees_beech/tree_beech_bush_a', 1.2 }, { ECA .. 'trees/trees_oak/tree_oak_bush_a', 1.26 },
    { ECA .. 'trees/ECA_coast_bush/generibush_small', 2.09 },     -- (tree_douglasfir_bush_b out: a few flat broken fronds)
    { ECA .. 'trees/trees_aspen/tree_aspen_bush_b', 2.47 },
    { ECA .. 'trees/trees_aspen/tree_aspen_bush_c', 3.27 },     -- (the stock survey 2026-11-16)
  },
  rock = {
    { ECA .. 'rocks/eca_rock_small', 0.6 }, { ECA .. 'rocks/rock_01_a_large_a', 0.7 }, { ECA .. 'rocks/eca_rock_small_2', 0.9 },
    { ECA .. 'rocks/eca_rock_medium_1', 1.5 }, { ECA .. 'rocks/eca_rock_medium_2', 1.6 }, { ECA .. 'rocks/eca_rock_big_narrow', 1.9 },
    { ECA .. 'rocks/eca_rock_big_wide', 1.9 },
    -- (the asset survey 2026-11-19, heights from the shapes' bounds) Small Island's small stones
    { SIR .. 'GC_rock_01_a_small_a', 0.18 }, { SIR .. 'GC_rock_boulder_01', 0.25 }, { SIR .. 'GC_rock_boulder_02', 0.27 },
  },
  pine_west = {
    { WCA .. 'trees/trees_conifer/pine_radiata_small', 8.6 }, { WCA .. 'trees/trees_conifer/pine_radiata_forest', 13.3 },
    { WCA .. 'trees/trees_conifer/pine_radiata_large', 13.2 }, { WCA .. 'trees/trees_conifer/pine_radiata_weathered', 13.2 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_a', 19.6 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_d', 21.7 },
    { IT .. 'trees/trees_italy/scots_pine', 18.9 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_b', 21.4 },
  },
  -- (34) the coast redwoods, their fog belt's 25 m+ conifers only (server vegetation.redwood_belt; were pine_west's
  -- tallest anywhere, the gallery 2026-11-17)
  redwood = {
    { WCA .. 'trees/trees_conifer/redwood_split', 38.1 }, { WCA .. 'trees/trees_conifer/redwood_tall', 38.5 },
    { WCA .. 'trees/trees_conifer/redwood_broad', 38.5 },
  },
  oak_west = {
    { WCA .. 'trees/trees_oak/oak_d', 7.1 }, { WCA .. 'trees/trees_oak/oak_b', 8.2 }, { WCA .. 'trees/trees_oak/oak_c', 8.4 },
    { WCA .. 'trees/trees_oak/oak_a', 9.6 }, { WCA .. 'trees/trees_eucalyptus/eucalyptus_double', 14.7 },
    { WCA .. 'trees/trees_eucalyptus/eucalyptus_tall', 22.5 },
  },
  -- coconut-type palms (Jungle Rock Island's), the tropics' climates only (server vegetation.species_groups, 34: the fan
  -- and date palms are palm_dry's, every other climate's; the gallery 2026-11-17: the two kinds were mixed here)
  palm = {
    { JRI .. 'trees/trees_palm/palm_tiny', 3.0 },     -- (2026-11-16: a young palm for 3-5 m, was palm_small at 0.4)
    { JRI .. 'trees/trees_palm/palm_small', 8.9 }, { JRI .. 'trees/trees_palm/palm_short', 9.1 },
    { JRI .. 'trees/trees_palm/palm_bend_sml', 10.24 }, { JRI .. 'trees/trees_palm/palm_medium', 18.0 },
    { JRI .. 'trees/trees_palm/palm_bend', 18.8 }, { JRI .. 'trees/trees_palm/palm_tall', 25.3 },
  },
  juniper = {
    { UT .. 'trees/Juniper/Juniper_bush_large_01', 2.6 }, { UT .. 'trees/Juniper/Juniper_tree_04', 4.5 },
    { UT .. 'trees/Juniper/Juniper_tree_03', 5.2 }, { UT .. 'trees/Juniper/Juniper_tree_01', 6.3 },
    { UT .. 'trees/Juniper/Juniper_tree_02', 7.4 }, { UT .. 'trees/Juniper/Juniper_ancient_01', 7.5 },
    { UT .. 'trees/Juniper/Juniper_bush_large_dry_01', 2.65 },     -- (the stock survey 2026-11-15)
    -- (2026-11-24, the gallery: the two dying junipers, a few yellow needles on grey wood; their Juniper_bark is Utah's
    -- juniper_bark, the material names' case aside)
    { UT .. 'trees/Juniper/Juniper_bush_small_dry_03', 2.85 }, { UT .. 'trees/Juniper/Juniper_bush_large_dry_02', 2.89 },
  },
  -- (2026-10-16: not JV's deserttree_bush_tiny: it ships no imposter, and the one the engine baked into its temp
  -- folder while the leaf material did not resolve is solid no-texture orange, kept for good: orange bushes at range)
  desert_shrub = {
    { UT .. 'groundcover/s_gc_utah_grey_bush_01', 0.7 }, { JV .. 'groundcover/s_gc_jv_dry_bush_01', 0.7 },
    { UT .. 'groundcover/s_gc_utah_grey_bush_03', 1.0 },
    { JV .. 'groundcover/s_gc_jv_dry_bush_03', 1.0 }, { UT .. 'trees/Juniper/Juniper_bush_small_01', 1.2 },
    { UT .. 'trees/Juniper/Juniper_bush_small_dry_01', 2.0 }, { UT .. 'trees/Juniper/Juniper_bush_medium_01', 2.4 },
    { JV .. 'trees/deserttrees/deserttree_bush_medium', 2.9 },
    -- (the stock survey 2026-11-15)
    { UT .. 'trees/Juniper/Juniper_bush_small_02', 2.15 }, { JV .. 'trees/deserttrees/deserttree_bush_medium_dead', 2.5 },
    -- (the stock survey 2026-11-16: low dry and dead bushes, the groundcover kind as the grey bushes above)
    { UT .. 'groundcover/s_gc_dead_bush_02', 0.71 }, { JV .. 'groundcover/s_gc_jv_dry_bush_04', 1.06 },
    -- (2026-11-20, the unused stock survey) West Coast USA's big bunchgrass clump (no imposter: a low shape, drawn to
    -- desert_shrub's 160 m)
    { WCA .. 'trees/grassclump_large', 1.2 },
    { UT .. 'trees/Juniper/Juniper_bush_small_dry_02', 2.15 },
    -- (the asset survey 2026-11-19: the rest of Utah's and Johnson Valley's low dry bushes)
    { UT .. 'groundcover/s_gc_dead_bush_01', 0.37 }, { UT .. 'groundcover/s_gc_utah_grey_bush_02', 0.71 },
    { JV .. 'groundcover/s_gc_jv_dry_bush_02', 0.71 }, { UT .. 'groundcover/s_gc_dry_plant_03', 0.99 },
    { UT .. 'groundcover/s_gc_utah_grey_bush_04', 1.06 },
    -- (2026-11-24, the gallery: the last of them; "Juniper_bark ... in no level" before was the material names' case,
    -- Utah's juniper_bark) a dead juniper branch on the ground, the dying junipers, the dry bunchgrasses, a green and a
    -- grey sage-like dry plant, the white-flowered one (no imposter: low shapes, as the grey bushes)
    { UT .. 'trees/Juniper/Juniper_dead_branch_01', 1.28 },
    { UT .. 'trees/Juniper/Juniper_bush_small_dry_03', 2.85 }, { UT .. 'trees/Juniper/Juniper_bush_large_dry_02', 2.89 },
    { JV .. 'groundcover/s_gc_dry_grass_01', 0.71 }, { JV .. 'groundcover/s_gc_dry_grass_02', 1.06 },
    { UT .. 'groundcover/s_gc_dry_plant_01', 0.71 }, { JV .. 'groundcover/s_gc_jv_dry_plant_03', 0.99 },
    { UT .. 'groundcover/s_gc_white_flower_02', 0.48 }, { UT .. 'groundcover/s_gc_white_flower_01', 0.74 },
  },
  desert_rock = {
    { UT .. 'rocks/rock_01_a_small_a', 0.3 }, { UT .. 'rocks/utah_rock_flat_a', 0.5 }, { UT .. 'rocks/utah_boulder_5', 0.6 },
    { JV .. 'rocks/s_rocks_desert_small_01', 0.9 }, { JV .. 'rocks/s_rocks_desert_medium_03', 1.4 },
    { UT .. 'rocks/utah_boulder_3', 1.7 }, { UT .. 'rocks/utah_boulder_1', 1.9 }, { JV .. 'rocks/s_rocks_desert_medium_01', 2.1 },
    -- (the asset survey 2026-11-19) Utah's pebble scatters and Small Island's stones
    { UT .. 'groundcover/pebbles/s_cg_pebble_01', 0.13 }, { SIR .. 'GC_rock_boulder_01', 0.25 },
    { UT .. 'groundcover/pebbles/s_cg_pebble_05', 0.45 }, { UT .. 'groundcover/pebbles/s_cg_pebble_03', 0.7 },
    { UT .. 'groundcover/pebbles/s_cg_pebble_02', 0.65 }, { UT .. 'groundcover/pebbles/s_cg_pebble_04', 0.73 },     -- (2026-11-24)
  },
  door = {     -- the stock Building Architect kit (art_shapes.zip; global materials)
    { '/art/shapes/common/building_architect_modules/doors/R_HS_A_DR_01_100x210', 2.2 },
    { '/art/shapes/common/building_architect_modules/doors/R_HS_B_DR_03_100x210', 2.2 },
  },
  signal = { { '/art/shapes/objects/s_trafficlight_boom_sn', 9.4 } },      -- (setup: M.STATIC_SIGNAL)
  signal_left = { { '/temp/beamngEarth/shapes/s_trafficlight_boom_left_v1', 9.4 } },
  stop = { { '/levels/east_coast_usa/art/shapes/signs_usa/sign_stop', 3.0 } },
  giveway = { { '/art/shapes/garage_and_dealership/Clutter/italy_traf_sign_give_way', 3.0 } },
  -- a low wooden yard fence, 5.4 m along its x (server buildings._front_fence)
  fence = { { ECA .. 'buildings/eca_bld_wood_fence_c', 1.3 } },
  -- company signs on big boxes, warehouses and restaurants (server buildings._wall_sign; West Coast USA's firms)
  wallsign_logistics = { { WCA .. 'objects/sign_logistics', 5.8 } }, wallsign_rentabox = { { WCA .. 'objects/sign_rentabox', 5.7 } },
  wallsign_lemon = { { WCA .. 'objects/sign_lemon', 3.6 } }, wallsign_turboburger = { { WCA .. 'objects/sign_turboburger', 2.4 } },
  -- speed-limit signs (server furniture.speed_signs: the road graph's limit, where a model exists)
  speed30 = { { UT .. 'ut_roadsigns/ut_30_speed_limit', 2.6 } }, speed40 = { { UT .. 'ut_roadsigns/ut_40_speed_limit', 2.6 } },
  speed50 = { { UT .. 'ut_roadsigns/ut_50_speed_limit', 2.6 } }, speed60 = { { UT .. 'ut_roadsigns/ut_60_speed_limit', 2.6 } },
  speed70 = { { UT .. 'ut_roadsigns/ut_70_speed_limit', 2.6 } },
  -- (the round km/h signs, speedk30 .. speedknone: vienna_convention_speed_signs.lua, installed below)
  hydrant = { { '/levels/west_coast_usa/art/shapes/objects/hydrant1', 1.5 } },
  -- a toll plaza's island with its booth (server buildings.toll_booth_rows; the user, 2026-10-21: "west coast has one,
  -- reference that"): 22 m along its local y, 1.6 m wide
  tollbooth = { { WCA .. 'objects/s_toll_booth_center', 4.96 } },
  bench = { { ECA .. 'clutter/clutter_city_bench_wood', 0.9 } },
  bin = { { '/art/shapes/garage_and_dealership/Clutter/clutter_city_bin_round', 1.1 }, { WCA .. 'objects/garbage_bin_a', 1.1 } },
  polelamp = { { ECA .. 'buildings/electrical_pole_lamp', 1.1 } },
  -- the mapped OpenStreetMap lamps' posts by lamp_mount (server worldprops._street_lamps; PR #981 by wyo-backroads)
  streetlight_high_mast = { { '/levels/driver_training/art/shapes/buildings/s_light_pole_high_mast', 18.03 } },
  streetlight_straight_mast = { { '/levels/driver_training/art/shapes/buildings/s_light_pole', 12.25 } },
  streetlight_double_arm = { { '/art/shapes/objects/pole_light_double', 13.76 } },
  -- a mapped lamp in a square or pedestrian area, or mapped low: the small island's park post (3.5 m, no arm;
  -- server worldprops.PED_LAMP; the user, 2026-11-28: "smaller pedestrian lights")
  streetlight_pedestrian = { { '/levels/small_island/art/shapes/buildings/si_lampost', 3.48 } },
  high_mast_light = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_lamp_lens', 1.0 } },   -- (a high mast's lens)
  streetlight = { { '/art/shapes/garage_and_dealership/Clutter/eca_lamppost', 9.0 } },
  -- the local lamp posts of Europe and its neighbours (server citylamps.py; tools/build_city_lamps.py)
  eu_lamp_steel = { { '/levels/beamng_earth/art/shapes/beamngEarth/city_lamps/bne_lamp_eu_steel', 9.0 } },
  eu_lamp_concrete = { { '/levels/beamng_earth/art/shapes/beamngEarth/city_lamps/bne_lamp_eu_concrete', 9.0 } },
  pole = { { '/levels/automation_test_track/art/shapes/objects/s_powerpole_3wire', 9.2 } },
  -- optional French demo (server poleprofiles.py): original mesh, three LODs, one lean collision hull
  pole_concrete_recessed = { { '/levels/beamng_earth/art/shapes/beamngEarth/regional_poles/bne_pole_concrete_recessed', 8.5 } },
  fr_wood_pole = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_wood_pole', 8.5 } },
  eu_wood_pole = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_wood_neutral', 8.5 } },
  fr_lantern = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_lantern', 5.4 } },
  fr_j1 = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_j1', 1.3 } },
  fr_j3 = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_j3', 1.3 } },
  fr_j6 = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_j6', 1.05 } },
  fr_j4_l = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_j4_l', 1.85 } },
  fr_j4_r = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_j4_r', 1.85 } },
  fr_signpost = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture/bne_fr_signpost', 2.7 } },
  fr_lantern_light = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_lamp_lens', 1.0 } },
  -- high-voltage lines' towers (server powerlines.py): the stock lattice tower (West Coast USA's is the same shape)
  pylon = { { '/levels/automation_test_track/art/shapes/objects/pylon', 35.8 } },
  -- lines under 100 kV (server powerlines.G_POLE): the game's own wooden power pole (its procedural power lines')
  hvpole = { { '/art/shapes/common/power_lines_procedural/electric_pole_wood_old_01', 9.96 } },
  -- substations (server powerlines.py): West Coast USA's switchgear (its yard's parts), the gantries the lines end at,
  -- the chain-link fence around them (2.04 m panels)
  gantry = { { WCA .. 'objects/substation_truss', 12.73 } },
  sub_breaker = { { WCA .. 'objects/substation_circuitbreaker', 5.48 } },
  sub_mast = { { WCA .. 'objects/substation_lightning', 25.29 } },
  sub_support = { { WCA .. 'objects/substation_support', 4.94 } },
  sub_transformer = { { WCA .. 'objects/substation_transformer', 6.18 } },
  sub_fence = { { WCA .. 'objects/s_chainlink_old', 1.76 } },
  -- the street lamps' lenses (furniture.py G_LENS; lit at night: nightlights.lua)
  lamplens = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_lamp_lens', 1.0 } },
  lampglow = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_lamp_glow', 1.0 } },
  -- level crossings' equipment (server railways.crossing_props; tools/build_rail_crossing_props.py): a crossbuck or a
  -- St Andrew's cross on its post, a mast with lamps, a gate (its arm raised; _l mirrored for left-hand traffic)
  rrcross = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_crossbuck', 3.263 } }, rrcross_eu = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_cross_eu', 3.263 } },
  rrflash = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_flasher', 4.7 } }, rrflash_eu = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_flasher_eu', 4.7 } },
  rrgate = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_gate', 8.25 } }, rrgate_l = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_gate_l', 8.25 } },
  rrgate_eu = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_gate_eu', 8.25 } }, rrgate_eu_l = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_gate_eu_l', 8.25 } },
  rrbuffer = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_buffer', 1.8 } }, rrwalk = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_rr_walk', 2.52 } },
  -- railway catenary mast with its cantilever (server catenary.py; tools/blender/build_catenary.py); its +x toward the track
  catmast = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_cat_mast', 9.0 } },
  catmast_eu = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_cat_steel', 9.3 } },
  -- a rigid portal's posts (the girder between them is the tile's wire mesh: server catenary.portal_wires)
  catpost = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_cat_post_su', 10.4 } },
  catpost_eu = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_cat_post_eu', 10.4 } },
  -- the Mediterranean basin's Cs climates (server vegetation.G_MEDITERRANEAN): Italy's own trees, already loaded with
  -- its folder (MATERIALS); heights measured from the shapes' bounds (the asset survey, 2026-11-10)
  -- (2026-11-17, the gallery: Italy's holm_oak* shapes wear oak_leaves_01/02, East Coast USA's deciduous oak leaves,
  -- lobed, and turned rust-brown with them in the fall: no evergreen holm oak (Quercus ilex) look in a summer-dry
  -- climate's woods all year. Out; the evergreen cork oaks, olive, pines, cypress and scraggly broadleaves stay.
  -- 2026-11-24: back as evergreen copies, M.SHAPE_COPIES)
  mediterranean = {
    { IT .. 'trees/trees_italy/olive', 4.3 }, { IT .. 'trees/trees_italy/cypress_tree', 7.2 },
    { IT .. 'trees/trees_italy/cork_oak_medium', 11.2 }, { IT .. 'trees/trees_italy/maritime_pine_2', 11.9 },
    { IT .. 'trees/trees_italy/maritime_pine', 12.0 }, { IT .. 'trees/trees_italy/cork_oak_large_1', 13.9 },
    -- (the stock survey 2026-11-15) the young maritime pine, the scraggly broadleaves, the slender forest cork oak
    -- (Italy's forest fillers: single trees ~0.5 of their height across)
    { IT .. 'trees/trees_italy/maritime_pine_bush', 5.05 },
    { IT .. 'trees/trees_italy/scraggly_2', 8.52 }, { IT .. 'trees/trees_italy/scraggly', 9.55 },
    { IT .. 'trees/trees_italy/cork_oak_filler_small', 10.1 }, { IT .. 'trees/trees_italy/scraggly_tree_filler_1', 10.7 },
    { IT .. 'trees/trees_italy/cork_oak_filler_large', 13.42 },     -- (the asset survey 2026-11-19; a filler: forest only)
  },
  -- (35) the world's own groups (server vegetation._world_groups), from shapes already in MATERIALS' folders:
  -- the savannas' and the dry country's acacias: Johnson Valley's mesquite / acacia bush, Italy's feathery scraggly
  -- trees, Jungle Rock Island's umbrella-crowned filler (alone it reads as an acacia or a miombo tree) and its ceiba
  -- (a baobab's or a fig's lone giant)
  savanna = {
    { JV .. 'trees/deserttrees/deserttree_bush_medium', 2.9 },
    { IT .. 'trees/trees_italy/scraggly_2', 8.52 }, { IT .. 'trees/trees_italy/scraggly', 9.55 },
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_filler', 20.2 },
    { JRI .. 'trees/trees_tropical_1/tro_tree_1_huge', 20.6 },
    -- (2026-11-24, the gallery) Johnson Valley's gnarled, thin-leaved desert tree (a mesquite's or an ironwood's look)
    { JV .. 'trees/deserttrees/deserttree_dead', 10.61 },
  },
  -- the subtropics' and the south's evergreen broadleaf (laurel) forests: Italy's evergreen cork oaks (the look of
  -- Castanopsis, Lithocarpus, the live oaks, Nothofagus dombeyi), the island's young and lianad broadleaves
  laurel = {
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_tiny', 6.13 },
    { IT .. 'trees/trees_italy/cork_oak_medium', 11.2 }, { IT .. 'trees/trees_italy/cork_oak_large_1', 13.9 },
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_medium', 18.53 },
  },
  -- the maritime and Mediterranean pines (Pinus pinaster, pinea, halepensis, brutia): Italy's maritime pines, and its
  -- Scots pine for the tall straight forest-grown ones (the Landes', Galicia's)
  pine_maritime = {
    { IT .. 'trees/trees_italy/maritime_pine_bush', 5.05 }, { IT .. 'trees/trees_italy/maritime_pine_2', 11.9 },
    { IT .. 'trees/trees_italy/maritime_pine', 12.0 }, { IT .. 'trees/trees_italy/scots_pine', 18.9 },
  },
  -- Far clumps (server vegetation.CLUMP_OF, GitHub #1074): one item for a forest square's 4-8 trees, shown only
  -- beyond CLUMP_M (FAR_ONLY) where those trees are not (rows with a negative scale). The stock maps' own forest
  -- fillers, in the materials of the single trees they stand for (no new materials); heights from their bounds
  -- (the asset survey, 2026-11-10).
  conifer_clump = { { ECA .. 'trees/trees_douglasfir/tree_douglasfir_group_low', 22.6 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_group', 23.09 } },     -- (the stock survey 2026-11-15)
  deciduous_clump = {
    { ECA .. 'trees/trees_oak/tree_oak_forest_group', 18.4 }, { ECA .. 'trees/trees_beech/tree_beech_forest_group', 23.8 },
    -- (the stock survey 2026-11-15) a low wide group of beeches and a tall narrow one of birches
    { ECA .. 'trees/trees_beech/tree_beech_small_forest_group', 14.17 }, { ECA .. 'trees/trees_aspen/tree_aspen_forest_group', 20.1 },
  },
  oak_west_clump = { { WCA .. 'trees/trees_oak/oak_a_distant', 9.8 } },
  -- vineyards' rows (server vegetation.vineyard_items): Italy's grape_vine_group, three rows 2.45 m apart and 15.9 m
  -- long along its x (out to 450 m, GROUP_MAX_M: beyond it the ground photo shows the rows)
  vine = { { IT .. 'trees/trees_italy/grape_vine_group', 2.6 } },
  -- the rows' rest up to the field's edge and its roads (server vegetation._row_fill): Italy's single row, 5.5 m
  -- along its x (the height as the group's: the server sends the same, at scale 1)
  vine_row = { { IT .. 'trees/trees_italy/grape_vine', 2.6 } },
  -- round bales after the harvest (server vegetation.bale_items): the stock race props, straw on farmland, wrapped
  -- silage on meadows; by hemisphere, shown in their season only (SEASON)
  straw_n = { { '/assets/meshes/props/race_event/equipment/s_haybaleround_large_01', 1.22 } },
  silage_n = { { '/assets/meshes/props/race_event/equipment/s_haybaleround_alt_01', 1.18 } },
  mediterranean_clump = { { IT .. 'trees/trees_italy/cork_oak_filler_center', 14.14 } },     -- (the stock survey
  -- 2026-11-15; holm_oak_filler_center out 2026-11-17: deciduous oak leaves, brown in the fall; back 2026-11-24 as an
  -- evergreen copy, M.SHAPE_COPIES)
  eucalyptus_clump = { { WCA .. 'trees/trees_eucalyptus/eucalyptus_group', 20.3 } },
  -- regional trees (server vegetation.regional's zones; heights from the shapes' bounds, the asset survey 2026-11-10):
  -- Australia's eucalypts (West Coast USA's), temperate Europe's riverside poplars and North America's hot-desert
  -- creosote bushes (Automation Test Track's)
  eucalyptus = { { WCA .. 'trees/trees_eucalyptus/eucalyptus_double', 14.7 },
    { WCA .. 'trees/trees_eucalyptus/eucalyptus_tall', 22.5 } },
  poplar = { { ATT .. 'trees/trees_poplar/s_poplar_large_01', 16.5 }, { ATT .. 'trees/trees_poplar/s_poplar_large_02', 23.1 },
    { ATT .. 'trees/trees_poplar/s_poplar_large_03', 23.03 } },     -- (the stock survey 2026-11-15)
  creosote = { { ATT .. 'trees/trees_shrub/shrub_c', 1.15 }, { ATT .. 'trees/trees_shrub/shrub_b', 1.63 },
    -- (2026-11-20, the unused stock survey) West Coast USA's Spanish bayonets: yuccas among the Mojave's and the
    -- Sonoran's creosote (no imposter: low shapes, drawn to creosote's 250 m)
    { WCA .. 'trees/spanishbayonet1', 1.6 }, { WCA .. 'trees/spanishbayonet2', 1.6 },
    { ATT .. 'trees/trees_shrub/shrub_a', 2.43 },
    -- (the stock survey 2026-11-16) West Coast USA's big old creosotes (its trees_shrub d-g: the same m_creosote_*
    -- materials as Automation Test Track's, loaded with that folder; leaves_thin from WCA .. 'trees')
    { WCA .. 'trees/trees_shrub/shrub_e', 3.18 }, { WCA .. 'trees/trees_shrub/shrub_f', 3.21 },
    { WCA .. 'trees/trees_shrub/shrub_d', 3.78 }, { WCA .. 'trees/trees_shrub/shrub_g', 5.02 } },
  -- Eurasia's species (server vegetation.species_groups, 29; the stock survey 2026-11-15, heights from the shapes'
  -- bounds, to be checked in game): East Coast USA's "aspen" shapes wear the game's birch bark and leaves
  -- (/assets/materials/tree/birch); Scots pines (Italy's) with Monterey pines and a young maritime pine for variety;
  -- Douglas firs stand in for spruces (no stock spruce)
  birch = {
    { ECA .. 'trees/trees_aspen/tree_aspen_small_low', 6.05 }, { ECA .. 'trees/trees_aspen/tree_aspen_small_b', 8.18 },
    { ECA .. 'trees/trees_aspen/tree_aspen_small_a', 8.3 }, { ECA .. 'trees/trees_aspen/tree_aspen_small_c', 9.7 },
    { ECA .. 'trees/trees_aspen/tree_aspen_small_d', 10.37 }, { ECA .. 'trees/trees_aspen/tree_aspen_large_b', 10.43 },
    { ECA .. 'trees/trees_aspen/tree_aspen_large_a', 10.45 }, { ECA .. 'trees/trees_aspen/tree_aspen_forest_a', 15.62 },
    { ECA .. 'trees/trees_aspen/tree_aspen_forest_b', 18.5 },
    { ECA .. 'trees/trees_aspen/tree_aspen_small_low_group', 6.03 },     -- (2026-11-24: a clump of young birches)
  },
  oak = {
    { ECA .. 'trees/trees_oak/tree_oak_sml_a', 8.6 }, { ECA .. 'trees/trees_oak/tree_oak_sml_b', 9.5 },
    { ECA .. 'trees/trees_oak/tree_oak_large_c', 15.5 },     -- (not tree_oak_large_a: as deciduous)
    { ECA .. 'trees/trees_oak/tree_oak_large_b', 15.9 }, { ECA .. 'trees/trees_oak/tree_oak_forest_a', 15.9 },
    { ECA .. 'trees/trees_oak/tree_oak_forest_b', 16.0 },
  },
  beech = {
    { ECA .. 'trees/trees_beech/tree_beech_bush_e', 6.51 }, { ECA .. 'trees/trees_beech/tree_beech_bush_d', 7.23 },
    { ECA .. 'trees/trees_beech/tree_beech_small_c', 9.9 }, { ECA .. 'trees/trees_beech/tree_beech_small_b', 11.6 },
    { ECA .. 'trees/trees_beech/tree_beech_small_d', 13.32 }, { ECA .. 'trees/trees_beech/tree_beech_large_c', 17.4 },
    { ECA .. 'trees/trees_beech/tree_beech_forest_a', 20.2 }, { ECA .. 'trees/trees_beech/tree_beech_large_b', 21.1 },
    { ECA .. 'trees/trees_beech/tree_beech_forest_b', 21.75 },
  },
  -- (2026-11-16, the user's test: Italy's scots_pine_filler, a sparse forest filler meant to be seen among other trees,
  -- stood alone like no pine in Poland; West Coast USA's sparse forest Monterey pine out too: a young maritime pine,
  -- a young Monterey pine for 7-11 m, Italy's Scots pine above, M.pick scaling it down to 12 m)
  -- (2026-11-17, the user's test at Gorzyce, Silesia: a stand of nothing but one Scots pine, clones in a row: the
  -- weathered and large Monterey pines back for 10-17 m so M.pick has several to choose from at every height)
  -- (2026-11-17, the gallery: Italy's maritime_pine_bush is a round bush, no young Scots pine; the young Monterey pine,
  -- conical with whorls as a young Scots pine is, scaled down for the smallest)
  pine_eu = {
    { WCA .. 'trees/trees_conifer/pine_radiata_small', 8.6 },
    { WCA .. 'trees/trees_conifer/pine_radiata_large', 13.2 }, { WCA .. 'trees/trees_conifer/pine_radiata_weathered', 13.2 },
    { IT .. 'trees/trees_italy/scots_pine', 18.9 },
    -- (2026-11-24, the gallery: back as a forest tree only, its filler name keeps it off pine_eu_open: a crowd-grown
    -- Scots pine, bare trunk, crown up top, as a pine wood's are)
    { IT .. 'trees/trees_italy/scots_pine_filler', 14.21 },
  },
  spruce = {
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_d', 5.01 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_c', 7.78 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_b', 11.2 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_a', 13.4 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_c', 18.9 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_a', 19.6 },
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_b', 21.4 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_d', 21.7 },
  },
  -- dead trees in the forests (species_groups' SNAG_SHARE)
  snag_broad = { { ECA .. 'trees/trees_oak/tree_oak_dead_b', 8.7 }, { ECA .. 'trees/trees_oak/tree_oak_dead_a', 12.54 } },
  -- (tree_douglasfir_dead is a fallen fir, 15 m long: dead wood's since 2026-11-17, not a standing snag)
  snag_conifer = { { ECA .. 'trees/trees_douglasfir/tree_douglasfir_dead_02', 13.96 } },
  -- (55) the veteran oaks, rare inside loose broadleaf woods only (server vegetation.veteran_oaks: 11-17 m, near the
  -- shape's own 13.2 m, so its flared trunk stays an old oak's ~2-3 m)
  oak_veteran = { { ECA .. 'trees/trees_oak/tree_oak_large_a', 13.22 } },
  -- (55) the tropics' giant filler, a 24 m dome of aerial roots and vines, in remote forest only (server vegetation
  -- G_TRO_GIANT: a quarter of the thickets' places, 80 m or more from any road; it stood by a road like a hut before)
  tro_giant = { { JRI .. 'trees/trees_tropical_2/tro_tree_2_filler_04', 24.26 } },
  -- warm towns' palms outside the tropics (species_groups' DRY_PALMS): West Coast USA's fan palms, Italy's date palms
  palm_dry = {
    { WCA .. 'trees/trees_palm/fanpalm_short', 10.6 }, { WCA .. 'trees/trees_palm/fanpalm_skirt', 11.7 },
    { IT .. 'trees/trees_italy/italy_palm_1_short', 11.74 }, { WCA .. 'trees/trees_palm/fanpalm_full', 13.8 },
    { IT .. 'trees/trees_italy/italy_palm_1', 13.77 }, { WCA .. 'trees/trees_palm/fanpalm_tall', 18.5 },
    { WCA .. 'trees/trees_palm/fanpalm_slim', 20.8 },
  },
  birch_clump = { { ECA .. 'trees/trees_aspen/tree_aspen_forest_group', 20.1 } },
  -- the bushes by the climate (server vegetation.shrub_groups, 30; the stock survey 2026-11-16, heights from the shapes'
  -- bounds, every tree-kind shape with its imposter; the grey bushes are groundcover shapes as desert_shrub's):
  -- the summer-dry climates' maquis and garrigue, California's chaparral (Italy's bushes, Utah's junipers and low grey
  -- bushes)
  maquis = {
    { UT .. 'groundcover/s_gc_utah_grey_bush_01', 0.7 }, { UT .. 'groundcover/s_gc_utah_grey_bush_03', 1.0 },
    { UT .. 'trees/Juniper/Juniper_bush_small_01', 1.2 },     -- (not generibush: its leaves turn in the fall, seasonlook)
    { UT .. 'trees/Juniper/Juniper_bush_medium_01', 2.4 },
    -- (Italy's fluffy_bush: a darker copy, M.SHAPE_COPIES)
    { IT .. 'trees/trees_italy/cork_oak_bush_medium', 3.04 }, { IT .. 'trees/trees_italy/scraggly_bush', 3.8 },
    -- (the asset survey 2026-11-19) the tall maquis: Italy's large cork oak bush and its tall-plant bush
    { IT .. 'trees/trees_italy/cork_oak_bush_large', 5.7 }, { IT .. 'trees/trees_italy/tall_plant_bush', 5.93 },
    -- (not Italy's tall_plant: a 7.7 x 2.3 m strip of tall plants 2.5 m high, a hedge piece, not a bush: blocks in the
    -- maquis; 2026-11-23)
  },
  -- the north's and the mountains' tops: birch / willow scrub (the birch-barked aspen bushes), spruce saplings, junipers
  shrub_north = {
    { UT .. 'trees/Juniper/Juniper_bush_small_01', 1.2 },
    { ECA .. 'trees/trees_aspen/tree_aspen_bush_a', 2.2 }, { ECA .. 'trees/trees_aspen/tree_aspen_bush_b', 2.47 },
    { UT .. 'trees/Juniper/Juniper_bush_large_01', 2.6 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_bush_a', 2.7 },
    { ECA .. 'trees/trees_aspen/tree_aspen_bush_c', 3.27 },
  },
  -- the rainforests', mangroves' and savannas' bushes (Jungle Rock Island's), in the open and in the canopy's gaps
  shrub_tropical = {
    { JRI .. 'trees/trees_palm/palm_tiny', 3.0 }, { JRI .. 'trees/bush_tropical_1/tro_tree_1_bush_large', 3.38 },
    { JRI .. 'trees/bush_tropical_1/tro_bush_small', 3.9 }, { JRI .. 'trees/trees_tropical_2/tro_tree_2_bush_huge', 3.95 },
  },
  -- (34) the tropics' forest floor: the wide-leaved shade plants (monstera and the like), never in the open (server
  -- vegetation.shrub_groups: the understory scatter only; the gallery 2026-11-17)
  tro_understory = {
    { JRI .. 'trees/tropical_wide_leaves/tropical_plant_02_a', 2.77 }, { JRI .. 'trees/trees_palm/palm_tiny', 3.0 },
    { JRI .. 'trees/tropical_wide_leaves/tropical_plant_03_e', 3.19 }, { JRI .. 'trees/tropical_wide_leaves/tropical_plant_03_a', 3.33 },
    { JRI .. 'trees/tropical_wide_leaves/tropical_plant_01_b', 3.64 },
    -- (the asset survey 2026-11-19) the other wide-leaved plants, and the low vine bushes for the smallest
    { JRI .. 'trees/vines/vine_bush_small', 0.55 }, { JRI .. 'trees/vines/vine_bush_wide', 0.92 },
    { JRI .. 'trees/vines/vine_bush_large', 1.25 }, { JRI .. 'trees/tropical_wide_leaves/tropical_plant_03_b', 2.5 },
    { JRI .. 'trees/vines/vine_bush_wide_b', 1.12 },     -- (2026-11-24: a low mat of vines 8 m across)
    { JRI .. 'trees/tropical_wide_leaves/tropical_plant_02_b', 3.2 }, { JRI .. 'trees/tropical_wide_leaves/tropical_plant_03_d', 4.48 },
    { JRI .. 'trees/tropical_wide_leaves/tropical_plant_01_a', 5.99 }, { JRI .. 'trees/tropical_wide_leaves/tropical_plant_03_c', 6.21 },
    { JRI .. 'trees/tropical_wide_leaves/tropical_plant_01_c', 6.41 },
  },
  -- the tropics' vine-draped thicket (a 9 m dome of aerial roots, 6.6 m high), only in remote forest on level ground
  -- (server vegetation._remote_floor: it stood by a road like a hut, the user's test 2026-11-16)
  tro_thicket = { { JRI .. 'trees/bush_tropical_2/tro_bush_2_small', 6.6 } },
  -- (48) the tropics' dead wood (server vegetation.THICKET_SHARE): Jungle Rock Island's fallen palm fronds and branches,
  -- its fallen giant (34 m long); heights given in dead wood's 1-3 m so each draws at about its own size (as deadwood's)
  deadwood_tropical = {
    { JRI .. 'trees/trees_palm/deadpalm_03', 1.0 }, { JRI .. 'trees/trees_palm/deadpalm_02', 1.25 },
    { JRI .. 'trees/trees_palm/deadpalm_01', 1.5 }, { JRI .. 'trees/vines/vine_ground_medium', 1.6 },     -- (2026-11-20)
    { JRI .. 'trees/vines/vine_ground_large', 1.75 }, { JRI .. 'trees/vines/vine_ground_small', 1.1 },     -- (2026-11-24)
    { JRI .. 'trees/trees_tropical_2/deadbranch_02', 2.0 }, { JRI .. 'trees/trees_tropical_2/deadbranch_04', 2.25 },
    { JRI .. 'trees/trees_tropical_2/deadbranch_03', 2.5 }, { JRI .. 'trees/trees_tropical_2/deadbranch_01', 2.75 },
    { JRI .. 'trees/trees_tropical_1/tro_tree_1_fallen', 2.95 },
  },
  -- dead wood on the forest floor: a stump, fallen branches, fallen beeches (East Coast USA's)
  deadwood = {
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_chopped', 1.0 }, { ECA .. 'trees/trees_douglasfir/fir_dead_branches', 1.51 },
    { ECA .. 'trees/trees_beech/tree_beech_dead_a', 2.07 }, { ECA .. 'trees/trees_beech/tree_beech_dead_b', 2.98 },
    -- a fallen fir, 15 m long (its bounds 7.3 m high with the broken branches up; given as 2.9 so dead wood's 1-3 m
    -- items draw it at about its own size: the gallery 2026-11-17, it was a standing snag's shape)
    { ECA .. 'trees/trees_douglasfir/tree_douglasfir_dead', 2.9 },
  },
  oak_clump = { { ECA .. 'trees/trees_oak/tree_oak_forest_group', 18.4 } },
  beech_clump = { { ECA .. 'trees/trees_beech/tree_beech_forest_group', 23.8 },
    { ECA .. 'trees/trees_beech/tree_beech_small_forest_group', 14.17 } },
  tropical = {
    { JRI .. 'trees/bush_tropical_1/tro_bush_huge', 5.5 },     -- (tro_bush_2_small: tro_thicket's since 2026-11-16)
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_filler', 20.2 }, { JRI .. 'trees/trees_tropical_1/tro_tree_1_huge', 20.6 },
    { JRI .. 'trees/trees_tropical_1/tro_tree_1_filler', 33.0 },
    -- (the stock survey 2026-11-15) the gaps between 6 and 20 m
    { JRI .. 'trees/bush_tropical_2/tro_bush_2_tiny', 5.19 }, { JRI .. 'trees/trees_tropical_2/tro_tree_2_tiny', 6.13 },
    { JRI .. 'trees/bush_tropical_2/tro_bush_2_tiny_b', 6.45 },     -- (the asset survey 2026-11-19)
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_medium', 18.53 }, { JRI .. 'trees/trees_tropical_1/tro_tree_1_filler_02', 29.62 },
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_tall', 32.28 },
    -- (the stock survey 2026-11-16) the island's wide-crowned fillers and its second tall tree (not tro_tree_2_filler_04:
    -- a dome of aerial roots and vines like the thicket's, a hut of a tree; the gallery 2026-11-17)
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_tall_02', 26.98 },
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_filler_03', 30.15 }, { JRI .. 'trees/trees_tropical_2/tro_tree_2_filler_02', 33.11 },
    -- (2026-11-24, the gallery: no imposter of its own, the engine bakes one; its materials in MATERIALS' folders: West
    -- Coast USA's oak_leaves, the island's tropical 1 and 2)
    { JRI .. 'trees/trees_tropical_2/tro_tree_2_large', 20.88 },
  },
}
-- The mapped trees' species (server natural.SPECIES, BNE_NATURAL_TREES: OpenStreetMap's genus / species / leaf type on
-- natural=tree and tree rows): the stock shapes of that kind, all in folders MATERIALS already loads and all already
-- drawn by other groups (no new shape's cost; only BARE's leafless oaks are new); heights from the shapes' bounds (the
-- asset survey, 2026-11-10)
-- (a mapped oak, beech or birch is the species rules' group of that name, CATALOG above: the same shapes for a mapped
-- tree and a modelled one; the veteran oak is its own group, oak_veteran, never a mapped street tree)
M.CATALOG.pine = {
  { WCA .. 'trees/trees_conifer/pine_radiata_small', 8.6 }, { IT .. 'trees/trees_italy/maritime_pine_2', 11.9 },
  { IT .. 'trees/trees_italy/maritime_pine', 12.0 }, { WCA .. 'trees/trees_conifer/pine_radiata_large', 13.2 },
  { WCA .. 'trees/trees_conifer/pine_radiata_forest', 13.3 }, { IT .. 'trees/trees_italy/scots_pine', 18.9 },
}
M.CATALOG.fir = {       -- (spruces, firs, larches, cedars, hemlocks: the Douglas firs)
  { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_b', 11.2 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_small_a', 13.4 },
  { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_c', 18.9 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_a', 19.6 },
  { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_b', 21.4 }, { ECA .. 'trees/trees_douglasfir/tree_douglasfir_large_d', 21.7 },
}
-- (a mapped redwood: the species rules' redwood group, CATALOG above)
M.CATALOG.cypress = { { IT .. 'trees/trees_italy/cypress_tree', 7.2 } }
M.CATALOG.olive = { { IT .. 'trees/trees_italy/olive', 4.3 } }
M.CATALOG.holm_oak = {  -- (evergreen oaks and the evergreen broadleaves' stand-in; the evergreen copies, SHAPE_COPIES)
  { IT .. 'trees/trees_italy/holm_oak_city_small', 5.6 }, { IT .. 'trees/trees_italy/holm_oak_city_tall', 9.6 },
  { IT .. 'trees/trees_italy/holm_oak', 12.9 },
}
-- the mapped deciduous broadleaf forests (BNE_NATURAL_LEAF=season) by hemisphere: their leafy broadleaves, bare in
-- their winter months (LEAFOFF: East Coast USA's leafless oaks; applySeason, at setup only)
M.CATALOG.leafoff_n = M.CATALOG.deciduous
M.CATALOG.leafoff_s = M.CATALOG.deciduous
M.LEAFOFF = { leafoff_n = { 12, 1, 2, 3 }, leafoff_s = { 6, 7, 8, 9 } }
M.BARE = { { ECA .. 'trees/trees_oak/tree_oak_dead_b', 8.69 }, { ECA .. 'trees/trees_oak/tree_oak_dead_a', 12.54 } }
-- Winter's bare trees (baretrees.lua, set only while the server has winter on): (stock shape, the row's rank) -> the
-- shape drawn, a deciduous tree's bare copy or itself.
M.bareMap = nil
-- Italy's authored three-metre crash barrier and two end treatments. The back-facing variants reuse
-- the same mesh with its longitudinal/lateral axes reversed; the caps are swapped to flare outwards.
M.CATALOG.guardrail = { { '/art/shapes/objects/italy_guardrails_basic', 0.9 } }
M.CATALOG.guardrail_start = { { '/art/shapes/objects/italy_guardrails_basic_end_cw', 0.9 } }
M.CATALOG.guardrail_end = { { '/art/shapes/objects/italy_guardrails_basic_end_ccw', 0.9 } }
M.CATALOG.guardrail_back = { { '/art/shapes/objects/italy_guardrails_basic', 0.9 } }
M.CATALOG.guardrail_back_start = { { '/art/shapes/objects/italy_guardrails_basic_end_ccw', 0.9 } }
M.CATALOG.guardrail_back_end = { { '/art/shapes/objects/italy_guardrails_basic_end_cw', 0.9 } }
-- Collision is enabled only inside M.SOLID_M by the common Forest-item path; farther rails stay render-only.
M.GROUP_MAX_M.guardrail = 4000
M.GROUP_MAX_M.guardrail_start = 4000
M.GROUP_MAX_M.guardrail_end = 4000
M.GROUP_MAX_M.guardrail_back = 4000
M.GROUP_MAX_M.guardrail_back_start = 4000
M.GROUP_MAX_M.guardrail_back_end = 4000
-- Median barriers (server medians.py) and mapped jersey / cable barriers (guardrails.py), in the same rows: the stock
-- 3 m jersey barrier (it runs along its y axis: the rows' basis says so) and its sloped end; the mod's cable barrier
-- (tools/build_median_props.py: four ropes and a post every 3 m).
-- Mapped driving features (server drivefeat.py, BNE_ROAD_BARRIERS / BNE_RAIL_PROPS; tools/build_drive_props.py): lift
-- gates (down / raised), a field gate's leaf, height restrictor frames by road width, low bollards, railway signals,
-- ground signals and point machines. Heights: each model's top.
do
  local DP = '/levels/beamng_earth/art/shapes/beamngEarth/bne_dp_'
  for g, h in pairs({ liftgate = 1.04, liftgate_up = 5.55, gate = 1.35, hr4 = 2.5, hr6 = 2.5, hr8 = 2.5, hr10 = 2.5,
                      bollard = 0.95, rsignal = 4.75, rsignal_dwarf = 0.8, point = 0.37 }) do
    M.CATALOG['dp_' .. g] = { { DP .. g, h } }
    M.GROUP_MAX_M['dp_' .. g] = (g == 'rsignal' or g:sub(1, 2) == 'hr') and 500 or 300
    M.ONE_SPELLING['dp_' .. g] = true
  end
  -- the mapped lamps' lenses by their light:colour (server furniture.LENS_COLOURS, BNE_LAMP_TAGS): the stock lens,
  -- their own night light colour (nightlights.lua)
  for _, g in ipairs({ 'lamplens_white', 'lamplens_yellow' }) do
    M.CATALOG[g] = M.CATALOG.lamplens
    M.GROUP_MAX_M[g] = M.GROUP_MAX_M.lamplens
    M.NO_COLLIDE[g] = true
  end
end
M.CATALOG.jersey = { { '/art/shapes/objects/jerseybarrier_3m', 0.88 } }
M.CATALOG.jersey_end = { { '/art/shapes/objects/jerseybarrier_end', 0.88 } }
M.CATALOG.cable = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_cable_barrier', 1.0 } }
-- A pin flag (server golf.py, tools/build_golf_flag.py): 2.05 m, origin on the ground, pennant local +Y.
M.CATALOG.golfflag = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_golf_flag', 2.05 } }
M.GROUP_MAX_M.jersey = 4000
M.GROUP_MAX_M.jersey_end = 4000
M.GROUP_MAX_M.cable = 1500
M.CATALOG.kantstolpe = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_kantstolpe', 1.05 } }   -- (Sweden's post)
M.GROUP_MAX_M.kantstolpe = 800
M.CATALOG.giveway_b1 = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_giveway_b1', 2.30 } }   -- (Sweden's yellow give-way)
M.GROUP_MAX_M.giveway_b1 = 300
-- Sweden's signs (server sesigns.py, tools/build_median_props.py's SE_SIGNS): their shapes, heights and how far out they show.
local SE_SIGNS = { se_f17 = 2.70, se_f17_400 = 2.78, se_f17_300 = 2.78, se_f17_200 = 2.78, se_f18_11 = 2.70, se_f18_12 = 2.70,
  se_f18_21 = 2.70, se_f2 = 3.50, se_c1 = 2.10, se_b3 = 2.60, se_e1 = 2.70, se_e2 = 2.70,
  se_a19 = 2.30, se_c1_t = 2.70, se_e16_r = 2.40, se_e16_l = 2.40,
  se_e9 = 2.70, se_e10 = 2.70 }
for g, h in pairs(SE_SIGNS) do
  M.CATALOG[g] = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_' .. g, h } }
  M.GROUP_MAX_M[g] = 500
end
-- Germany's junction signs (server designs.py GROUPS and HEIGHTS, tools/build_median_props.py's DE_SIGNS): each
-- mesh is its sign at its true size (Größe 1 to 3, some over a 1002 plate, a roundabout's 205 over its 215), so rows
-- carry these heights and draw at 1:1. Few items a tile: one spelling each (ONE_SPELLING), shown out to 300 m.
local DE_SIGNS = { de_z205_g1 = 2.519, de_z205 = 2.742, de_z205_g3 = 3.038, de_z206_g1 = 2.9, de_z206 = 2.9,
  de_z206_g3 = 3.05, de_z301_g1 = 2.519, de_z301 = 2.742, de_z301_g3 = 3.038, de_z306_g1 = 2.571, de_z306 = 2.816,
  de_z306_g3 = 3.142, de_z307_g1 = 2.571, de_z307 = 2.816, de_z307_g3 = 3.142, de_z205_p0_g1 = 2.989,
  de_z205_p0 = 3.392, de_z205_p0_g3 = 3.838, de_z205_p1_g1 = 2.989, de_z205_p1 = 3.392, de_z205_p1_g3 = 3.838,
  de_z205_p2_g1 = 2.989, de_z205_p2 = 3.392, de_z205_p2_g3 = 3.838, de_z205_p3_g1 = 2.989, de_z205_p3 = 3.392,
  de_z205_p3_g3 = 3.838, de_z205_p4_g1 = 2.989, de_z205_p4 = 3.392, de_z205_p4_g3 = 3.838, de_z205_p5_g1 = 2.989,
  de_z205_p5 = 3.392, de_z205_p5_g3 = 3.838, de_z205_p6_g1 = 2.989, de_z205_p6 = 3.392, de_z205_p6_g3 = 3.838,
  de_z205_p7_g1 = 2.989, de_z205_p7 = 3.392, de_z205_p7_g3 = 3.838, de_z205_p8_g1 = 2.989, de_z205_p8 = 3.392,
  de_z205_p8_g3 = 3.838, de_z205_p9_g1 = 2.989, de_z205_p9 = 3.392, de_z205_p9_g3 = 3.838, de_z206_p0_g1 = 3.55,
  de_z206_p0 = 3.55, de_z206_p0_g3 = 3.85, de_z206_p1_g1 = 3.55, de_z206_p1 = 3.55, de_z206_p1_g3 = 3.85,
  de_z206_p2_g1 = 3.55, de_z206_p2 = 3.55, de_z206_p2_g3 = 3.85, de_z206_p3_g1 = 3.55, de_z206_p3 = 3.55,
  de_z206_p3_g3 = 3.85, de_z206_p4_g1 = 3.55, de_z206_p4 = 3.55, de_z206_p4_g3 = 3.85, de_z206_p5_g1 = 3.55,
  de_z206_p5 = 3.55, de_z206_p5_g3 = 3.85, de_z206_p6_g1 = 3.55, de_z206_p6 = 3.55, de_z206_p6_g3 = 3.85,
  de_z206_p7_g1 = 3.55, de_z206_p7 = 3.55, de_z206_p7_g3 = 3.85, de_z206_p8_g1 = 3.55, de_z206_p8 = 3.55,
  de_z206_p8_g3 = 3.85, de_z206_p9_g1 = 3.55, de_z206_p9 = 3.55, de_z206_p9_g3 = 3.85, de_z306_p0_g1 = 3.041,
  de_z306_p0 = 3.466, de_z306_p0_g3 = 3.942, de_z306_p1_g1 = 3.041, de_z306_p1 = 3.466, de_z306_p1_g3 = 3.942,
  de_z306_p2_g1 = 3.041, de_z306_p2 = 3.466, de_z306_p2_g3 = 3.942, de_z306_p3_g1 = 3.041, de_z306_p3 = 3.466,
  de_z306_p3_g3 = 3.942, de_z306_p4_g1 = 3.041, de_z306_p4 = 3.466, de_z306_p4_g3 = 3.942, de_z306_p5_g1 = 3.041,
  de_z306_p5 = 3.466, de_z306_p5_g3 = 3.942, de_z306_p6_g1 = 3.041, de_z306_p6 = 3.466, de_z306_p6_g3 = 3.942,
  de_z306_p7_g1 = 3.041, de_z306_p7 = 3.466, de_z306_p7_g3 = 3.942, de_z306_p8_g1 = 3.041, de_z306_p8 = 3.466,
  de_z306_p8_g3 = 3.942, de_z306_p9_g1 = 3.041, de_z306_p9 = 3.466, de_z306_p9_g3 = 3.942,
  de_z205_z215_g1 = 3.169, de_z205_z215 = 3.392, de_z205_z215_g3 = 3.838 }
for g, h in pairs(DE_SIGNS) do
  M.CATALOG[g] = { { '/levels/beamng_earth/art/shapes/beamngEarth/bne_' .. g, h } }
  M.GROUP_MAX_M[g] = 300
  M.ONE_SPELLING[g] = true
end
-- Mapped chain-link fences and noise walls (server fences.py): West Coast USA's chain-link panel (2.04 m along
-- its x, the origin at the forward end) and its concrete noise blocker (4 m along its y).
M.CATALOG.chainlink = { { '/art/shapes/objects/s_chainlink_old', 1.76 } }
M.CATALOG.noisewall = { { WCA .. 'objects/s_concrete_noiseblocker', 2.4 } }
M.GROUP_MAX_M.chainlink = 800
M.GROUP_MAX_M.noisewall = 2000
for group, asset in pairs(require('beamngEarth/frFenceAssets')) do
  M.CATALOG[group] = { asset }
  M.GROUP_MAX_M[group] = 320
  M.ONE_SPELLING[group] = true
end
M.CATALOG.fr_hedge = { M.CATALOG.shrub[1] } -- Stock East Coast USA broadleaf shrub.
M.CATALOG.fr_fence_hedge = M.CATALOG.fr_hedge -- Older server rows still use the same stock bush.
M.GROUP_MAX_M.fr_hedge = 350
M.GROUP_MAX_M.fr_fence_hedge = 350
M.NO_COLLIDE.fr_hedge = true
M.NO_COLLIDE.fr_fence_hedge = true
-- the summer-dry climates' mapped hedges (server fences.med_hedge_rows): Italy's clipped cypress hedge, 2 m pieces
M.CATALOG.med_hedge = { { IT .. 'trees/trees_italy/cypress_hedge_3m', 1.64 } }
M.GROUP_MAX_M.med_hedge = 350
M.NO_COLLIDE.med_hedge = true
for group, asset in pairs(require('beamngEarth/frRadarAssets')) do
  M.CATALOG[group] = { { asset[1], asset[2] } }
  M.GROUP_MAX_M[group] = asset[3]
  M.ONE_SPELLING[group] = true
  M.NO_COLLIDE[group] = true
end
-- Picnic tables and grills in parks (server picnic.py): Utah's table (2 x 1.4 m, 0.85 m high) and East
-- Coast's grill. The table's materials live with Utah's buildings.
M.CATALOG.picnictable = { { UT .. 'buildings/ut_picnic_table_a', 0.85 } }
M.CATALOG.picnicgrill = { { ECA .. 'buildings/eca_BBQ', 1.48 } }
M.GROUP_MAX_M.picnictable = 400
M.GROUP_MAX_M.picnicgrill = 400
-- Bus shelters (server shelters.py): East Coast's glass stop. Its signed face is local +x, its long
-- side local y, and it sits 0.2 m below its origin.
M.CATALOG.busshelter = { { '/art/shapes/objects/s_busstop_ecu', 2.90 } }
M.GROUP_MAX_M.busshelter = 600
-- ... and the regional ones (server shelters.SHELTERS: Europe Italy's, the tropics Jungle Rock Island's, elsewhere
-- West Coast USA's; global materials), open toward local -x as the East Coast's
M.CATALOG.busshelter_it = { { '/art/shapes/objects/s_busstop_it', 3.11 } }
M.CATALOG.busshelter_jri = { { '/art/shapes/objects/s_busstop_jri', 2.99 } }
M.CATALOG.busshelter_wcu = { { '/art/shapes/objects/s_busstop_wcu', 3.12 } }
for _, g in ipairs({ 'busshelter_it', 'busshelter_jri', 'busshelter_wcu' }) do
  M.GROUP_MAX_M[g] = 600
  M.ONE_SPELLING[g] = true
end
-- Cell and water towers, shipping containers, the drag-strip billboard (poster included) and a stock barn
-- (server worldprops.py).
-- The height is the mesh's vertical size, so a row of that height is the model at 1:1.
M.CATALOG.celltower = { { JV .. 'misc/celltower', 28.93 } }
M.CATALOG.watertower = { { WCA .. 'objects/industrial_watertower', 26.16 } }
M.CATALOG.container = {
  { WCA .. 'objects/s_containers_20_white', 2.59 }, { WCA .. 'objects/s_containers_20_brown', 2.59 },
  { WCA .. 'objects/s_containers_40_white', 2.59 }, { WCA .. 'objects/s_containers_40_brown', 2.59 },
}
M.CATALOG.billboard = { { WCA .. 'objects/dragbillboard', 11.95 } }
M.CATALOG.barn = { { '/levels/hirochi_raceway/art/shapes/buildings/farm_barn', 8.41 } }
-- New York's rooftop water tanks (server buildings.tank_rows): Small Island's tank on legs (its materials with Small
-- Island's buildings)
M.CATALOG.rooftank = { { '/levels/small_island/art/shapes/buildings/si_water_tower', 6.1 } }
M.GROUP_MAX_M.rooftank = 1500
-- Places from the map data (server places.py; the user, 2026-11-10: "lets use as many assets as needed to give this
-- world detail and variety"). Heights are the shapes' vertical sizes (the asset survey's bounds), rows at 1:1 unless
-- the server scales them. Materials: West Coast USA's objects and Utah's buildings (both in MATERIALS), the rest global.
-- solar farms' panel tables (16 m long, the face along local +y)
M.CATALOG.solarpanel = { { WCA .. 'objects/solarpanel', 3.54 } }
M.GROUP_MAX_M.solarpanel = 1500
-- a container terminal's stacks: West Coast USA's 40 ft boxes (length along local y), the colour by the row's rank
M.CATALOG.stack = {
  { WCA .. 'objects/s_containers_40_white', 2.59 }, { WCA .. 'objects/s_containers_40_brown', 2.59 },
  { WCA .. 'objects/s_containers_40_nodeoline', 2.59 }, { WCA .. 'objects/s_containers_40_okudai', 2.59 },
  { WCA .. 'objects/s_containers_40_oilex', 2.59 }, { WCA .. 'objects/s_containers_40_folk', 2.59 },
  { WCA .. 'objects/s_containers_40_beamng', 2.59 },
}
M.GROUP_MAX_M.stack = 1200
-- its ship-to-shore cranes (Industrial's; the boom's long reach along local -y)
M.CATALOG.portcrane = { { '/levels/Industrial/art/shapes/buildings/ind_portcrane_a', 35.47 } }
M.GROUP_MAX_M.portcrane = 3000
-- marinas' boats (Italy's, global materials; their length along local x), one group each: the server fits each to
-- its berth
for _, b in ipairs({ { 'a', 5.46 }, { 'b', 9.40 }, { 'c', 7.89 }, { 'd', 9.17 }, { 'e', 13.93 } }) do
  M.CATALOG['boat_' .. b[1]] = { { IT .. 'buildings/italy_boat_small_' .. b[1], b[2] } }
  M.GROUP_MAX_M['boat_' .. b[1]] = 900
  M.ONE_SPELLING['boat_' .. b[1]] = true
end
-- trailer parks' homes and caravan sites' caravans (Utah's caravan, its length along local y)
M.CATALOG.caravan = { { UT .. 'buildings/ut_caravan_a', 2.85 } }
M.GROUP_MAX_M.caravan = 700
-- a construction site's tower crane (West Coast USA's s_crane_tower: its materials in WCA objects, loaded; the user
-- 2026-11-11 asked for a better one than Italy's low-poly pieces)
M.CATALOG.towercrane = { { WCA .. 'objects/s_crane_tower', 38.98 } }
M.GROUP_MAX_M.towercrane = 3000
for _, g in ipairs({ 'portcrane', 'caravan', 'towercrane' }) do M.ONE_SPELLING[g] = true end
-- mapped street furniture (server places.street_rows; the benches, bins and North America's hydrants are the groups
-- above): Europe's pillar hydrant and post box (Italy's, global materials), the US post box, a bicycle stand (4.2 m of
-- hoops along local x), a recycling bin
M.CATALOG.hydrant_eu = { { IT .. 'buildings/italy_clutter_fire_hydrant', 0.79 } }
M.CATALOG.postbox_eu = { { IT .. 'buildings/italy_clutter_mailboxstand', 1.60 } }
M.CATALOG.postbox_us = { { WCA .. 'objects/postbox_blue', 1.56 } }
M.CATALOG.bikestand = { { ECA .. 'clutter/clutter_city_bike_stand', 1.16 } }
M.CATALOG.recyclebin = { { JV .. 'misc/s_recyclebin_brown', 1.48 } }
-- obstruction lights on tall roofs (server places.warning_rows: West Coast USA's red marker light, emissive) and the
-- jet fans under a long tunnel's vault (places.tunnel_fan_rows: its fan housing and rotor)
M.CATALOG.warnlight = { { WCA .. 'objects/marker_light_red', 1.29 } }
M.CATALOG.jetfan = { { WCA .. 'objects/tunnel_ventilation_housing', 1.07 } }
M.CATALOG.jetfan_rotor = { { WCA .. 'objects/tunnel_ventilation_fan', 0.73 } }
M.GROUP_MAX_M.warnlight = 5000
M.GROUP_MAX_M.jetfan = 500
M.GROUP_MAX_M.jetfan_rotor = 500
for _, g in ipairs({ 'warnlight', 'jetfan', 'jetfan_rotor' }) do
  M.ONE_SPELLING[g] = true
  M.NO_COLLIDE[g] = true
end
for _, g in ipairs({ 'hydrant_eu', 'postbox_eu', 'postbox_us', 'bikestand', 'recyclebin' }) do
  M.GROUP_MAX_M[g] = 250
  M.ONE_SPELLING[g] = true
end
M.GROUP_MAX_M.celltower = 2500
M.GROUP_MAX_M.watertower = 2000
M.GROUP_MAX_M.container = 500
M.GROUP_MAX_M.billboard = 900
M.GROUP_MAX_M.barn = 800
M.GROUP_MAX_M.golfflag = 400
M.GROUP_MAX_M.vine = 450
M.GROUP_MAX_M.vine_row = 450
M.GROUP_MAX_M.creosote = 250       -- (as the other shrubs)
M.NO_COLLIDE.creosote = true
for _, g in ipairs({ 'maquis', 'shrub_north', 'shrub_tropical', 'tro_understory' }) do     -- (30: as the other shrubs)
  M.GROUP_MAX_M[g] = 250; M.NO_COLLIDE[g] = true
end
-- (2026-11-19: the low shapes that ship no imposter are drawn whole as far as they are drawn at all: a 1 m bush is ~5 px
-- at 160 m, a 0.2 m daisy patch ~1 px at 80 m, a log on the forest floor hidden by the undergrowth beyond 150 m. The
-- roundabouts' tufts 80 m (was 200), the desert bushes 160 m (250), the dead wood 150 m (200); the ferns keep 200 m,
-- they ship imposters)
M.GROUP_MAX_M.deadwood = 150; M.NO_COLLIDE.deadwood = true     -- (on the forest floor, as the ferns)
M.GROUP_MAX_M.deadwood_tropical = 150; M.NO_COLLIDE.deadwood_tropical = true
M.GROUP_MAX_M.tro_thicket = 250; M.NO_COLLIDE.tro_thicket = true     -- (44: the tropics' tangled thickets, as the shrubs)
-- (34) the hot deserts' bushes: desert_shrub without Utah's junipers (cold deserts' and mountains': the Great Basin,
-- Central Asia, Iran), server vegetation.shrub_groups for BWh / BSh; the gallery 2026-11-17
do
  local out = {}
  for _, v in ipairs(M.CATALOG.desert_shrub) do
    if not v[1]:find('/Juniper/', 1, true) then out[#out + 1] = v end
  end
  M.CATALOG.desert_shrub_hot = out
  M.GROUP_MAX_M.desert_shrub_hot = M.GROUP_MAX_M.desert_shrub
  M.NO_COLLIDE.desert_shrub_hot = M.NO_COLLIDE.desert_shrub
end
-- Trees in the open (server vegetation.OPEN_FROM, 31: within 15 m of a road, on built-up land): each group's _open
-- twin is its catalog without the forest-interior shapes: the forest trees and fillers (tall, thin, sparse: meant to be
-- seen among others; Italy's scots_pine_filler stood alone) and the mossy oaks (Moss_01 on the trunk: by an asphalt
-- road, the user's test 2026-11-16)
-- (2026-11-17, the user's test at Syrynka: a roadside row of tree_oak_large_a, a veteran oak with a huge flared,
-- gnarled trunk, the only open shape at 11-17 m: a wall of clones; all three large oaks are forest-only now)
-- (2026-11-17, the gallery: the conifers grown in a crowd, their lower half bare dead branches or a sparse crown up top
-- only: East Coast USA's douglasfir large_c / large_d / small_a, West Coast USA's weathered Monterey pine)
M.FOREST_ONLY = { '_forest', 'filler', 'tree_oak_large_', 'douglasfir_large_c', 'douglasfir_large_d',
  'douglasfir_small_a', 'pine_radiata_weathered' }
-- (2026-11-24, the user's Bali: liana-hung jungle giants with buttress roots by an asphalt road, their roots on the
-- sidewalk) Jungle Rock Island's trees that wear its hanging vines (tro_vines_2d), by name: the forest's only, as the
-- fillers (tro_tree_2_tall_02, tro_tree_2_large carry none and stay in the open)
M.FOREST_ONLY_NAMES = { tro_tree_1_huge = true, tro_tree_2_medium = true, tro_tree_2_tall = true }
function M.forestOnly(shape)
  if M.FOREST_ONLY_NAMES[shape:match('([^/]+)$') or ''] then return true end
  for _, k in ipairs(M.FOREST_ONLY) do
    if shape:find(k, 1, true) then return true end
  end
  return false
end
for _, g in ipairs({ 'deciduous', 'oak', 'birch', 'beech', 'pine_west', 'mediterranean', 'tropical', 'conifer', 'spruce',
  'pine_eu' }) do
  local out = {}
  for _, v in ipairs(M.CATALOG[g]) do
    if not M.forestOnly(v[1]) then out[#out + 1] = v end
  end
  M.CATALOG[g .. '_open'] = out
end
-- (2026-11-23) copies of stock shapes, written once into the user folder from the game's own files (as the static
-- signal; the user 2026-11-23: a new shape is fine done well): their materials renamed (mats) and copied from the stock
-- materials file under the new names, with a constant colour factor (tint) in the copy's definition. A material is
-- global: the renamed ones keep seasonlook off them (Italy's city holm oaks wear the deciduous oaks' oak_leaves_01 /
-- 02, which turn rust-brown in the fall; a holm oak is evergreen). The tint is in the definition before the shape first
-- draws, so its far imposter bakes in that colour too: no imposter reload (seasonlook leaves imposters alone since
-- 1.7.3: reloading them while trees streamed in hung GPUs, GitHub #535). Italy's fluffy_bush a pale sage green
-- (~0.40 0.46 0.32) among the maquis' ~0.30 0.36 0.20: it stood out on Makarska's slopes, near and far, the user's.
-- The same geometry and textures as the stock shapes: no cost beyond them.
M.HOLM_OAK_MATS = { oak_leaves_01 = 'bne_holm_oak_leaves_01', oak_leaves_02 = 'bne_holm_oak_leaves_02',
  m_oak_leaves_distant = 'bne_holm_oak_leaves_distant', m_oak_leaves_02_distant = 'bne_holm_oak_leaves_02_distant' }
local ITM = IT .. 'trees/trees_italy/main.materials.json'
local COPY = '/temp/beamngEarth/shapes/'
M.SHAPE_COPIES = {
  { stock = IT .. 'trees/trees_italy/holm_oak_city_small', out = COPY .. 'holm_oak_city_small_v1', h = 5.6,
    group = 'mediterranean_open', matfile = ITM, mats = M.HOLM_OAK_MATS },
  { stock = IT .. 'trees/trees_italy/holm_oak_city_tall', out = COPY .. 'holm_oak_city_tall_v1', h = 9.7,
    group = 'mediterranean_open', matfile = ITM, mats = M.HOLM_OAK_MATS },
  -- (2026-11-24, the user: "we can fix it the same way") the holm oak woods (the encinares, the macchia, Dalmatia's
  -- coast): Italy's holm oak in the woods and in the open, its crowd-grown fillers in the woods only (their names keep
  -- the filler mark), its young bushes in the maquis, its filler group as the far clump beside the cork oaks'
  { stock = IT .. 'trees/trees_italy/holm_oak', out = COPY .. 'holm_oak_v1', h = 12.86,
    group = { 'mediterranean', 'mediterranean_open' }, matfile = ITM, mats = M.HOLM_OAK_MATS },
  { stock = IT .. 'trees/trees_italy/holm_oak_filler_2', out = COPY .. 'holm_oak_filler_2_v1', h = 11.17,
    group = 'mediterranean', matfile = ITM, mats = M.HOLM_OAK_MATS },
  { stock = IT .. 'trees/trees_italy/holm_oak_filler_1', out = COPY .. 'holm_oak_filler_1_v1', h = 16.32,
    group = 'mediterranean', matfile = ITM, mats = M.HOLM_OAK_MATS },
  { stock = IT .. 'trees/trees_italy/holm_oak_bush', out = COPY .. 'holm_oak_bush_v1', h = 5.86,
    group = 'maquis', matfile = ITM, mats = M.HOLM_OAK_MATS },
  { stock = IT .. 'trees/trees_italy/holm_oak_bush_huge', out = COPY .. 'holm_oak_bush_huge_v1', h = 7.14,
    group = 'maquis', matfile = ITM, mats = M.HOLM_OAK_MATS },
  { stock = IT .. 'trees/trees_italy/holm_oak_filler_center', out = COPY .. 'holm_oak_filler_center_v1', h = 13.91,
    group = 'mediterranean_clump', matfile = ITM, mats = M.HOLM_OAK_MATS },
  { stock = IT .. 'trees/trees_italy/fluffy_bush', out = COPY .. 'fluffy_bush_v1', h = 2.47, group = 'maquis',
    matfile = ITM, mats = { fluffy = 'bne_fluffy_v1' }, tint = { bne_fluffy_v1 = { 0.74, 0.8, 0.62 } } },
  -- (replace: the copy stands for the stock shape in every group) Italy's olive: a silvery grey-green (~0.44 0.50
  -- 0.31), right near, but its far imposter has no shade of its own crown and shone off the hills (the user,
  -- 2026-11-23): its leaves a little darker, its distant LOD's more
  { stock = IT .. 'trees/trees_italy/olive', out = COPY .. 'olive_v1', replace = true, matfile = ITM,
    mats = { olive = 'bne_olive_v1', m_olive_distant = 'bne_olive_distant_v1' },
    tint = { bne_olive_v1 = { 0.85, 0.87, 0.8 }, bne_olive_distant_v1 = { 0.78, 0.8, 0.72 } } },
}
-- the copies into the catalog: a new shape into its group, a replacing one in place of its stock shape everywhere
local function swapShape(from, to)
  for _, list in pairs(M.CATALOG) do
    for _, v in ipairs(list) do if v[1] == from then v[1] = to end end
  end
end
for _, o in ipairs(M.SHAPE_COPIES) do
  if not o.replace then
    for _, g in ipairs(type(o.group) == 'table' and o.group or { o.group }) do table.insert(M.CATALOG[g], { o.out, o.h }) end
  end
  swapShape(o.stock, o.out)     -- (the stock shape stands nowhere its copy exists: dev's mapped holm oaks, natural.py)
end
M.CATALOG.straw_s, M.CATALOG.silage_s = M.CATALOG.straw_n, M.CATALOG.silage_n
for _, g in ipairs({ 'straw_n', 'straw_s', 'silage_n', 'silage_s' }) do M.GROUP_MAX_M[g] = 400; M.ONE_SPELLING[g] = true end
-- The months (1-12) a group shows in (server vegetation.bale_items: the bales after the harvest; the south's six months
-- on). Out of season its group is off (M.applySeason at setup: the date's month).
M.SEASON = { straw_n = { 7, 8, 9 }, straw_s = { 1, 2, 3 }, silage_n = { 5, 6, 7, 8, 9 }, silage_s = { 11, 12, 1, 2, 3 } }
-- Pure: whether a group is a road barrier's (guard rails, jersey and cable barriers): continuous runs, not thinned
-- below the tile cap.
function M.isBarrier(g)
  return g ~= nil and (g:sub(1, 9) == 'guardrail' or g:sub(1, 6) == 'jersey' or g == 'cable' or g == 'kantstolpe'
    or g:sub(1, 3) == 'se_' or g:sub(1, 3) == 'de_')      -- (a sign thinned away is a rule gone, not a tree fewer)
end

-- the Vienna Convention's round km/h signs: their shapes and how far out they show (CATALOG, GROUP_MAX_M)
vienna.install(M)
-- Experimental French traffic signs (BNE_FR_ROADS=on); faces look along -local Y.
for _, group in ipairs({'fr_giveway_m9c', 'fr_a1a', 'fr_a1b', 'fr_a1c', 'fr_a1d'}) do
  local height = group:match('^fr_a1') and 1.8 or 2.45
  M.CATALOG[group] = { { '/levels/beamng_earth/art/shapes/beamngEarth/fr_traffic/bne_' .. group, height } }
  M.GROUP_MAX_M[group] = 1000
end
-- Data generated with the meshes; one shared catalog for render/collision/LODs.
for group, a in pairs(require('beamngEarth/europeAssets')) do
  M.CATALOG[group] = { { a[1], a[2] } }
  M.GROUP_MAX_M[group] = a[3]
  if a[4] then M.NO_COLLIDE[group] = true end
end
for group, a in pairs(require('beamngEarth/europeRoadAssets')) do
  M.CATALOG[group] = { { a[1], a[2] } }
  M.GROUP_MAX_M[group] = a[3]
  M.ONE_SPELLING[group] = true
  if a[4] then M.NO_COLLIDE[group] = true end
end
for group, a in pairs(require('beamngEarth/europeStopAssets')) do
  M.CATALOG[group] = { { a[1], a[2] } }
  M.GROUP_MAX_M[group] = a[3]
  M.ONE_SPELLING[group] = true
end
-- The prop draw distance (settings propDistance; tq383 stage 1, opt-in): the class of each capped group it scales,
-- by what the object is (never a place). Only groups GROUP_MAX_M holds here, at module load, with a cap under 1000 m;
-- every other group (rocks, talus, town signs, the round speed signs, lamp glow, caps of 1000 m or more, anything
-- registered later) keeps its base cap at every level. Factors and the ladder are proposals (fable-r4 Part 2).
M.PROP_CLASS = {
  tuft = 'ground', fern = 'ground',
  shrub = 'shrub', desert_shrub = 'shrub', creosote = 'shrub', fr_hedge = 'shrub', fr_fence_hedge = 'shrub',
  door = 'door',
  fence = 'furniture', hydrant = 'furniture', bin = 'furniture', bench = 'furniture', bench_metal = 'furniture',
  hydrant_eu = 'furniture', postbox_eu = 'furniture', postbox_us = 'furniture', bikestand = 'furniture',
  recyclebin = 'furniture', picnictable = 'furniture', picnicgrill = 'furniture', busshelter = 'furniture',
  busshelter_it = 'furniture', busshelter_jri = 'furniture', busshelter_wcu = 'furniture',
  stop = 'sign', giveway = 'sign', giveway_b1 = 'sign', signal = 'sign', signal_left = 'sign', speed30 = 'sign',
  speed40 = 'sign', speed50 = 'sign', speed60 = 'sign', speed70 = 'sign', fr_signpost = 'sign', rrcross = 'sign',
  rrcross_eu = 'sign', rrflash = 'sign', rrflash_eu = 'sign', rrgate = 'sign', rrgate_l = 'sign', rrgate_eu = 'sign',
  rrgate_eu_l = 'sign',
  lamplens = 'lamp', lamplens_white = 'lamp', lamplens_yellow = 'lamp', high_mast_light = 'lamp', polelamp = 'lamp',
  fr_lantern_light = 'lamp', fr_lantern = 'lamp', fr_wood_pole = 'lamp', eu_wood_pole = 'lamp', fr_j1 = 'lamp',
  fr_j3 = 'lamp', fr_j4_l = 'lamp', fr_j4_r = 'lamp', fr_j6 = 'lamp', catmast = 'lamp', catmast_eu = 'lamp',
  catpost = 'lamp', catpost_eu = 'lamp',
}
-- (the junction and lane signs of the tables above, and the mapped fences' panels: the same classes)
for g in pairs(SE_SIGNS) do M.PROP_CLASS[g] = 'sign' end
for g in pairs(DE_SIGNS) do M.PROP_CLASS[g] = 'sign' end
for g in pairs(require('beamngEarth/frFenceAssets')) do M.PROP_CLASS[g] = 'furniture' end
-- (the regional stop signs the server swaps in for 'stop': the same class, so they scale with it)
for g in pairs(require('beamngEarth/europeStopAssets')) do M.PROP_CLASS[g] = 'sign' end
M.PROP_CLASS.stop_arret = 'sign'
M.PROP_CLASS.stop_dur = 'sign'
-- (the regional substitutes of classed groups, by name prefix over what is registered here: the server swaps them in
-- for the French and neutral groups above, so they scale with the same class: poles, chevrons and roadside markers,
-- the radar warning signs, the mapped railway signals)
for g in pairs(M.GROUP_MAX_M) do
  if not M.PROP_CLASS[g] then
    if g:find('^eu_pole_') then M.PROP_CLASS[g] = 'lamp'
    elseif g:find('^eu_chevron_') or g:find('^eu_marker_') or g:find('^fr_speed_warning_') or g:find('^dp_rsignal') then
      M.PROP_CLASS[g] = 'sign'
    end
  end
end
-- each level's factor by class (a class not named: 1.0); 'normal' scales nothing
M.PROP_SCALE = {
  far = { ground = 1.0, shrub = 1.25, door = 1.25, furniture = 1.5, sign = 1.5, lamp = 1.25 },
  farther = { ground = 1.25, shrub = 1.5, door = 1.5, furniture = 2.0, sign = 2.0, lamp = 1.5 },
}
M.PROP_RANK = { normal = 0, far = 1, farther = 2 }
-- a scaled cap snaps down to one of these (every one a base cap already in GROUP_MAX_M, so the band list's distinct
-- edges do not grow), never below the group's own base
M.PROP_LADDER = { 120, 150, 200, 250, 300, 350, 400, 500, 600, 700, 800, 1000, 1200, 1500 }
-- Pure: a base cap times a factor, snapped down to the ladder, never below the base (nil stays nil).
function M.propCap(base, factor)
  if base == nil or factor == nil or factor == 1.0 then return base end
  local want, best = base * factor, base
  for _, v in ipairs(M.PROP_LADDER) do
    if v <= want and v > best then best = v end
  end
  return best
end
local MATERIALS = {
  '/levels/beamng_earth/art/shapes/beamngEarth/fr_radars',
  '/levels/beamng_earth/art/shapes/beamngEarth/fr_fences',
  '/levels/beamng_earth/art/shapes/beamngEarth/europe_stops',
  '/levels/beamng_earth/art/shapes/beamngEarth/europe_road_details',
  '/levels/beamng_earth/art/shapes/beamngEarth/fr_traffic',
  '/levels/beamng_earth/art/shapes/beamngEarth/europe_infrastructure',
  '/levels/beamng_earth/art/shapes/beamngEarth/regional_poles',
  '/levels/beamng_earth/art/shapes/beamngEarth/city_lamps',
  '/levels/beamng_earth/art/shapes/beamngEarth/fr_furniture',
  '/levels/beamng_earth/art/shapes/beamngEarth/regional_signs',
  ECA .. 'trees/trees_oak', ECA .. 'trees/trees_beech', ECA .. 'trees/trees_aspen', ECA .. 'trees/trees_douglasfir',
  ECA .. 'trees/ECA_coast_bush', ECA .. 'trees/common', ECA .. 'trees', ECA .. 'rocks',
  WCA .. 'trees/trees_conifer', WCA .. 'trees/trees_oak', WCA .. 'trees/trees_eucalyptus', WCA .. 'trees/trees_palm',
  WCA .. 'trees', UT .. 'trees/Juniper', UT .. 'trees', UT .. 'groundcover', UT .. 'rocks', JV .. 'groundcover',
  JV .. 'rocks', JV .. 'trees/deserttrees', JV .. 'trees', JRI .. 'trees/trees_palm', JRI .. 'trees/trees_tropical_1',
  JRI .. 'trees/trees_tropical_2', JRI .. 'trees/bush_tropical_1', JRI .. 'trees/bush_tropical_2', JRI .. 'trees',
  JRI .. 'trees/vines_tropical',     -- tro_tree_1's vines and aerial roots (tro_vines_2d; orange without it)
  JRI .. 'trees/tropical_wide_leaves',     -- shrub_tropical's wide-leaved plants (tropical_wide_leaves, tropical_stem)
  JRI .. 'trees/vines',     -- the understory's vine bushes, the dead wood's ground vines (vine_leaves)
  UT .. 'groundcover/pebbles',     -- the desert rocks' pebble scatters (m_gc_pebbles)
  SIR,     -- Small Island's ground-cover stones (GC_utah_rocks_b)
  IT .. 'trees/trees_italy', IT .. 'trees', IT .. 'rocks', '/levels/automation_test_track/art/shapes/objects',
  ATT .. 'trees', ATT .. 'trees/trees_poplar', ATT .. 'trees/trees_shrub',     -- riverside poplars, creosote bushes
  '/levels/automation_test_track/art/shapes/buildings',     -- the utility pole's wood_trim / painted metal
  '/vehicles/common/loads/haybale', '/vehicles/common/loads/haybale/round',     -- the round bales (straw, silage)
  ECA .. 'signs_usa', '/art/shapes/objects', '/levels/east_coast_usa/art/shapes', WCA .. 'objects', ECA .. 'buildings',
  UT .. 'ut_roadsigns', UT .. 'buildings', '/levels/driver_training/art/shapes/race',
  '/levels/driver_training/art/shapes/buildings',     -- the mapped straight-mast lamp's (15 materials)
  JV .. 'misc',     -- the cell tower
  HIR .. 'groundcover',     -- the clover and daisy patches and ferns of a roundabout's island (server roundabouts.py)
  '/levels/hirochi_raceway/art/shapes/buildings',     -- the stock barn
  '/levels/small_island/art/shapes/buildings',     -- the rooftop water tank
  -- the toll booth's (its kerbs, glass, trim and lamps)
  '/art/shapes/garage_and_dealership/garage', '/art/shapes/garage_and_dealership', '/art/shapes/race/dragstrip',
  '/art/shapes/objects/windows_doors_reflective',
}

local stopwatch = require('beamngEarth/stopwatch')
M.clock = stopwatch.new      -- the tree frame's clock (FRAME_MS; tests: their own)
local tiles = {}        -- key "a:tx_ty" -> { anchor, cx, cy, f (flat items), s (stride), n, made = { i -> item }, shown }
-- ... their keys in an array too (key -> its index in tileAt), for the tree passes' loops over every tile: a numeric
-- loop is compiled, pairs() runs in LuaJIT's interpreter (5,500 tiles: most of a pass, 2026-11-02). setTile keeps both.
local tileList, tileAt = {}, {}
local function setTile(key, t)
  if t == nil then
    local i = tileAt[key]
    if i then
      local n = #tileList
      local last = tileList[n]
      tileList[i], tileAt[last] = last, i
      tileList[n], tileAt[key] = nil, nil
    end
  elseif not tileAt[key] then
    tileList[#tileList + 1] = key
    tileAt[key] = #tileList
  end
  tiles[key] = t
end
-- A tree pass's order (M.update): the keys, distances and targets of the tiles it changes, in arrays kept between passes, and their sort
-- keys: the distance in quarter metres times ORDER_SLOTS plus the entry's index (plain numbers: the default sort)
local ORDER_SLOTS = 2 ^ 20
local passOrder = { keys = {}, d = {}, sort = {}, want = {}, band = {}, near = {}, capd = {}, n = 0 }
function M.orderKey(d, i) return math.floor(math.min(d, 1e7) * 4) * ORDER_SLOTS + i end
local foci = {}         -- other vehicles' collision foci { x, y, r, trees } (M.setFoci, collisionfoci.lua)
local dirty = true      -- a tree pass has work (M.update: a pass with none is skipped)
local lastPass = nil    -- { anchor, x, y, vx, vy, clock } of the last full pass (M.update)
local ghostSince = nil               -- since the last rebase that left ghost tiles (M.transform)
local types = {}        -- "shape" / "shape#n" (not solid) -> TSForestItemData
local pop = {}          -- shape -> its items in the level
local basePop = {}      -- a shape's items in the level, all its spellings (M.SPLIT_ITEMS); spellBase: spelling -> shape
local spellBase = {}
local ready = false
M.made, M.removed, M.errors = 0, 0, 0
-- The items standing (every tile's t.made entries), kept as they change: status() counted them with pairs once a
-- second (the perf sampler) and on every hitch line (core perfContext), 3.4 ms at 0.5 M items and 9 ms at 1.6 M
-- (2026-11-11). M.COUNT_ITEMS = false: status() counts them again (the old way; tests compare both).
M.COUNT_ITEMS = true
local liveItems = 0
M.unknownGroups = {}      -- groups seen without a CATALOG entry (logged once each)

local pool = {}          -- ids of empty Forests to reuse
local forestCount = 0
local newForests = 0     -- Forests made this tree frame (FORESTS_PER_FRAME)
M.forests = 0

-- Groups the player turned off (settings: Rocks off, GitHub #5): not shown, removed where made. (After
-- MihneaTeodorStoica's PR #321.)
-- (lampglow: the lamps' far glow, night only: nightlights.lua turns it on after dusk)
M.groupOff = { lampglow = true }
-- The settings' tree density (settings.lua 'trees', the quality presets): scales of the rings' ranks (how many of a
-- tile's items show at a distance) and of the tiles' item caps; and the tree draw distance (settings 'treeDistance',
-- split from the density 2026-10-28, the user: "give player much more control in the graphics settings"): the rings'
-- and caps' distances, and the server's tree tile reach (core.sendGraphics treeScale: vegetation.SEND_M times it;
-- GHOST_FAR_M follows). 'normal': the defaults above. (Before the split 'trees' also set the distance: low 0.75,
-- medium 0.9, high 1.3, ultra 1.6; settings.lua migrates a saved level so.)
-- clump: CLUMP_M's factor (the far clumps start nearer on the low levels: GitHub #1074 asked for imposters only).
M.QUALITY_LEVELS = {
  lowest = { rank = 0.3, cap = 0.3, clump = 0.5 },     -- (GitHub #714: ~37 fps in a forest on Low, 3060 Ti at 1440p)
  low = { rank = 0.5, cap = 0.5, clump = 0.67 },
  medium = { rank = 0.7, cap = 0.7, clump = 0.85 },
  normal = { rank = 1.0, cap = 1.0, clump = 1.0 },
  high = { rank = 1.35, cap = 1.5, clump = 1.0 },
  ultra = { rank = 1.7, cap = 2.2, clump = 1.35 },
  extreme = { rank = 2.5, cap = 2.5, clump = 1.7 },    -- (rank 2.5: every item the server sends out to ~700 m x distance)
}
M.DISTANCES = { nearest = 0.6, near = 0.75, medium = 0.9, normal = 1.0, far = 1.3, farther = 1.6, max = 2.2 }
M.TILE_SEND_M, M.TILE_DROP_M = 1280, 1536     -- the server's vegetation SEND_M / DROP_M at distance 1
local BASE_RINGS, BASE_CAP, BASE_CLUMP = nil, nil, nil   -- (the defaults, copied at the first setQuality / setDistance)
M.quality = 'normal'
M.distance = 'normal'

-- Pure: the rings and caps of a density level and a distance level from the base ones.
function M.scaledRings(level, rings, caps, distance)
  local q = M.QUALITY_LEVELS[level] or M.QUALITY_LEVELS.normal
  local d = M.DISTANCES[distance or 'normal'] or 1.0
  local r, c = {}, {}
  for i, v in ipairs(rings) do
    r[i] = { v[1] >= 1e8 and v[1] or math.floor(v[1] * d + 0.5), math.min(1.0, v[2] * q.rank) }
  end
  for i, v in ipairs(caps) do
    c[i] = { v[1] >= 1e8 and v[1] or math.floor(v[1] * d + 0.5), math.floor(v[2] * q.cap + 0.5) }
  end
  return r, c
end

-- Pure: CLUMP_M of a density level and a distance level from the base distance.
function M.clumpDistance(level, distance, base)
  local q = M.QUALITY_LEVELS[level] or M.QUALITY_LEVELS.normal
  return math.floor((base or 200) * (q.clump or 1) * (M.DISTANCES[distance or 'normal'] or 1.0) + 0.5)
end

-- The server's tree tile reach factor for a distance level (core.sendGraphics treeScale).
function M.distanceScale(distance) return M.DISTANCES[distance or M.distance] or 1.0 end

local function rescale()
  if not BASE_RINGS then
    BASE_RINGS, BASE_CAP = {}, {}
    for i, v in ipairs(M.RINGS) do BASE_RINGS[i] = { v[1], v[2] } end
    for i, v in ipairs(M.TILE_CAP) do BASE_CAP[i] = { v[1], v[2] } end
    BASE_CLUMP = M.CLUMP_M
  end
  M.RINGS, M.TILE_CAP = M.scaledRings(M.quality, BASE_RINGS, BASE_CAP, M.distance)
  M.CLUMP_M = M.clumpDistance(M.quality, M.distance, BASE_CLUMP)
  M.GHOST_FAR_M = math.floor(M.TILE_SEND_M * M.distanceScale() + 0.5) + (M.TILE_DROP_M - M.TILE_SEND_M)
  M.refresh()
end

function M.setQuality(level)
  if not M.QUALITY_LEVELS[level] or level == M.quality then return false end
  M.quality = level
  rescale()
  return true
end

function M.setDistance(level)
  if not M.DISTANCES[level] or level == M.distance then return false end
  M.distance = level
  rescale()
  return true
end

function M.setGroupEnabled(groups, on)
  local changed = false
  for _, g in ipairs(groups) do
    if (M.groupOff[g] == true) == (on == true) then M.groupOff[g] = (not on) or nil; changed = true end
  end
  if changed then
    M.refresh()
    -- (their colliding items near the car: a collision rebuild once they are gone)
    local ok, roads = pcall(require, 'beamngEarth/roads')
    if ok and roads.requestCollision then roads.requestCollision() end
  end
  return changed
end

-- Pure: the n-th pool Forest's name.
-- (tests: .claude/devtools/floattrees.py reads the tiles' made items and their Forests' transforms)
function M.debugTiles() return tiles end
-- Does geotile tileKey (onGeoRows' key: 'p' / 'g' .. its geotile key) have its rows here?
function M.hasGeo(tileKey) return tiles['g:' .. tostring(tileKey)] ~= nil end

function M.forestName(n)
  return M.FOREST_NAME .. '_' .. tostring(n)
end

local function newForest()
  forestCount = forestCount + 1
  newForests = newForests + 1
  local f = createObject('Forest')
  f:registerObject(M.forestName(forestCount))
  if scenetree.MissionGroup then scenetree.MissionGroup:addObject(f) end
  M.forests = forestCount
  return f
end

-- The tile's Forest: its own, else one from the pool, else a new one; nil when this frame made its new ones already.
local function forest(t)
  local f = t.forestId and scenetree.findObjectById(t.forestId)
  while not f and #pool > 0 do
    f = scenetree.findObjectById(table.remove(pool))
    if f then f:setPosRot(0, 0, 0, 0, 0, 0, 1) end       -- a ghost's (M.transform) had the rebase's transform
  end
  if not f then
    if newForests >= M.FORESTS_PER_FRAME then return nil end
    f = newForest()
  end
  t.forestId = f:getID()
  return f
end

-- An emptied tile's Forest back to the pool.
local function releaseForest(t)
  if t.forestId then pool[#pool + 1] = t.forestId end
  t.forestId = nil
end

-- The stock boom's lamps (instanced_trafficlight) light by the object's instance colour, and a forest item has none:
-- every lamp glowed at once (GitHub #415). The static booms (the ones no switchable head of navgraph.lua stands in
-- for) use a copy of the shape whose lamps are dark lenses: written once into the user folder from the game's own
-- file, its lamp material renamed (STATIC_SIGNAL_MAT, unlit).
M.SIGNAL_STOCK = '/art/shapes/objects/s_trafficlight_boom_sn'
M.STATIC_SIGNAL = '/temp/beamngEarth/shapes/s_trafficlight_boom_static_v1'
M.STATIC_SIGNAL_LEFT = '/temp/beamngEarth/shapes/s_trafficlight_boom_left_static_v1'
M.STATIC_SIGNAL_MAT = 'bne_trafficlight_static'
function M.staticSignalDae(dae)      -- pure: the stock dae's text with its lamp material renamed (nil: not found)
  if type(dae) ~= 'string' or not dae:find('instanced_trafficlight', 1, true) then return nil end
  return (dae:gsub('instanced_trafficlight', M.STATIC_SIGNAL_MAT))
end
function M.staticSignalMaterial()
  return { [M.STATIC_SIGNAL_MAT] = { name = M.STATIC_SIGNAL_MAT, mapTo = M.STATIC_SIGNAL_MAT, class = 'Material',
    version = 1.5, Stages = { { baseColorMap = '/assets/materials/utility/trafficLight/instanced_trafficlight_lights.png',
      baseColorFactor = { 0.06, 0.06, 0.06, 1 }, roughnessFactor = 0.6, vertColor = true }, {}, {}, {} },
    translucent = true, translucentBlendOp = 'Add', castShadows = false } }
end
local function staticSignal()
  local dae, mat = M.STATIC_SIGNAL .. '.dae', M.STATIC_SIGNAL .. '.materials.json'
  if not FS:fileExists(dae) then
    local text = M.staticSignalDae(readFile(M.SIGNAL_STOCK .. '.dae'))
    if not text then return false end
    writeFile(dae, text)
  end
  if not FS:fileExists(mat) then writeFile(mat, jsonEncode(M.staticSignalMaterial())) end
  loadJsonMaterialsFile(mat)
  return FS:fileExists(dae)
end
local leftSignalReady = nil
local function staticLeftSignal()
  local left = require('beamngEarth/signalshape').ensureLeft()
  if not left then return false end
  local path = M.STATIC_SIGNAL_LEFT .. '.dae'
  if not FS:fileExists(path) then writeFile(path, M.staticSignalDae(readFile(left .. '.dae'))) end
  if not FS:fileExists(path) then return false end
  M.CATALOG.signal_left[1][1] = M.STATIC_SIGNAL_LEFT
  return true
end

-- Groups out of season off, in season on (SEASON); month: 1-12 (default the date's).
function M.applySeason(month)
  month = month or tonumber(os.date('%m'))
  for g, months in pairs(M.SEASON) do
    local on = false
    for _, m in ipairs(months) do if m == month then on = true end end
    M.groupOff[g] = (not on) or nil
  end
  for g, months in pairs(M.LEAFOFF) do      -- (the mapped deciduous forests: bare in their winter)
    local bare = false
    for _, m in ipairs(months) do if m == month then bare = true end end
    -- (with winter's bare trees on, baretrees.lua: the broadleaves, bare by its own rule, not the leafless snags)
    M.CATALOG[g] = (bare and not M.bareMap) and M.BARE or M.CATALOG.deciduous
  end
end

-- Pure: a dae's text with its materials renamed (mats: whole names only, the ids '<name>-material' / '-effect' with
-- them); nil without any.
function M.copyDae(dae, mats)
  if type(dae) ~= 'string' then return nil end
  local n = 0
  for from, to in pairs(mats) do
    local c
    dae, c = dae:gsub('%f[%w_]' .. from:gsub('_', '%%_') .. '%f[^%w_]', to)
    n = n + c
  end
  return n > 0 and dae or nil
end
function M.holmOakDae(dae) return M.copyDae(dae, M.HOLM_OAK_MATS) end
-- Pure: the renamed materials from the stock materials file's table: each as the stock one (name, mapTo; no
-- persistentId), its first stage's baseColorFactor times tint[new name] when given; nil when one is missing.
function M.copyMaterials(stock, mats, tint)
  if type(stock) ~= 'table' then return nil end
  local out = {}
  for from, to in pairs(mats) do
    local m = stock[from]
    if type(m) ~= 'table' then return nil end
    local c = {}
    for k, v in pairs(m) do c[k] = v end
    c.name, c.mapTo, c.persistentId = to, to, nil
    local t = tint and tint[to]
    if t and type(m.Stages) == 'table' then
      local stages = {}
      for k, v in pairs(m.Stages) do stages[k] = v end
      local s1 = {}
      for k, v in pairs(stages[1] or {}) do s1[k] = v end
      local f = type(s1.baseColorFactor) == 'table' and s1.baseColorFactor or { 1, 1, 1, 1 }
      s1.baseColorFactor = { (f[1] or 1) * t[1], (f[2] or 1) * t[2], (f[3] or 1) * t[3], f[4] or 1 }
      stages[1] = s1
      c.Stages = stages
    end
    out[to] = c
  end
  return out
end
function M.holmOakMaterials(stock) return M.copyMaterials(stock, M.HOLM_OAK_MATS) end
local function copyShape(o)
  local mat, dae = o.out .. '.materials.json', o.out .. '.dae'
  if not FS:fileExists(mat) then
    local mats = M.copyMaterials(jsonDecode(readFile(o.matfile) or ''), o.mats, o.tint)
    if not mats then return false end
    writeFile(mat, jsonEncode(mats))
  end
  loadJsonMaterialsFile(mat)
  if not FS:fileExists(dae) then
    local text = M.copyDae(readFile(o.stock .. '.dae'), o.mats)
    if not text then return false end
    writeFile(dae, text)
  end
  return FS:fileExists(dae)
end
local function dropCopy(o)
  if o.replace then swapShape(o.out, o.stock); return end     -- (the stock shape back)
  for _, g in ipairs(type(o.group) == 'table' and o.group or { o.group }) do
    local out = {}
    for _, v in ipairs(M.CATALOG[g]) do if v[1] ~= o.out then out[#out + 1] = v end end
    M.CATALOG[g] = out
  end
  swapShape(o.out, o.stock)     -- (where it stood for the stock shape: back)
end

local function setup()
  if ready then return true end
  M.applySeason()
  for _, m in ipairs(MATERIALS) do
    local p = m .. '/main.materials.json'
    if not FS or FS:fileExists(p) then pcall(loadJsonMaterialsFile, p) end
  end
  pcall(loadJsonMaterialsFile, '/levels/beamng_earth/art/shapes/beamngEarth/golf_flag.materials.json')
  if FS and readFile and writeFile then
    local ok, made = pcall(staticSignal)
    if ok and made then M.CATALOG.signal[1][1] = M.STATIC_SIGNAL
    else log('W', 'beamngEarth.trees', 'static signal shape: ' .. tostring(made)) end
    for _, o in ipairs(M.SHAPE_COPIES) do
      local okC, madeC = pcall(copyShape, o)
      if not (okC and madeC) then
        dropCopy(o)
        log('W', 'beamngEarth.trees', 'shape copy ' .. o.out .. ': ' .. tostring(madeC))
      end
    end
  else
    for _, o in ipairs(M.SHAPE_COPIES) do dropCopy(o) end
  end
  ready = true
  return true
end

-- Other vehicles' collision foci (collisionfoci.lua, through core.lua): solid trees round the ones with trees.
function M.setFoci(f) foci = f or {} end

-- Pure: the item type's name of a shape, solid (collides) or not.
function M.typeName(shape, solid)
  return 'bngEarthTree_' .. shape:gsub('[^%w]', '_') .. (solid and '' or '_n')
end

local function itemType(shape, solid)
  local key = solid and shape or (shape .. '#n')
  local d = types[key]
  if d then return d end
  local name = M.typeName(shape, solid)
  d = scenetree.findObject(name)
  if not d then
    d = (worldEditorCppApi and worldEditorCppApi.createObject) and worldEditorCppApi.createObject('TSForestItemData')
      or createObject('TSForestItemData')
    if not d then return nil end
    local compiled = shape:sub(-5) == '.cdae'     -- (the cliff rocks, winter's bare trees: compiled copies)
    d:setField('shapeFile', 0, compiled and shape or (shape .. '.dae'))
    d:setField('collidable', 0, solid and '1' or '0')
    local rock = shape:find('cliff_talus_', 1, true) ~= nil
    d:setField('windScale', 0, rock and '0' or '0.4')
    d:setField('branchAmp', 0, rock and '0' or '0.1'); d:setField('detailAmp', 0, rock and '0' or '0.2')
    d:registerObject(name)
    if Sim and Sim.getDataBlockSet then Sim.getDataBlockSet():addObject(d) end
  end
  types[key] = d
  return d
end

-- Trees and bushes (35, the user's test at Syrynka 2026-11-18: a wall of the same two birch shapes at one height):
-- the canopy height model's tops are good to a couple of metres at best (CHMv2's error), the trees grow, and no row
-- of them is one height, planted the same year or not. So a tree's drawn height varies about its measured one by up
-- to HEIGHT_VARY either way (a triangular spread, fixed by its rank: the same tree looks the same at every visit), and
-- its shape is picked among at least MIN_VARIANTS near its height when the catalog has them (the windows widened in
-- VARIANT_WINDOWS' steps; furniture and props keep the first window that has any: their sizes are authored).
M.HEIGHT_VARY = 0.15
M.MIN_VARIANTS = 3
-- (2026-11-20) the windows widen upward, not down: a taller shape drawn smaller keeps a slender trunk, a shorter one
-- scaled up 1.6 times had a trunk 1.6 times as thick (the user's Rogowska: trunks through each other). Trees scaled
-- 1.5x or more on real cells: Pennsylvania 5.6 -> 1.3 %, Finland 3.1 -> 0.1 %, the Black Forest 17 -> 9 %, Syrynka
-- 19 -> 13 % (its 25 m oaks: the catalog's tallest oak is 16 m)
M.VARIANT_WINDOWS = { { 0.8, 1.25 }, { 0.75, 1.5 }, { 0.75, 1.8 } }
function M.varies(group)
  return townsigns.TREE_GROUPS[group] or M.FAR_ONLY[group] or false
end
local function frac(x) return x - math.floor(x) end
local PROP_WINDOWS = { { 0.8, 1.25 }, { 0.6, 1.6 } }

-- A tree's lean (the user's test at Syrynka 2026-11-18: East Coast USA's forest birches are straight upright
-- cylinders, a turn about the vertical does not change one, a stand of them read as one shape repeated): a few degrees
-- off the vertical in a direction of its own, both from its rank (the same tree leans the same way at every visit),
-- most trees nearly upright (the lean's size ~ u^2). The conifers stand straighter (their gravitropism; a leaning fir
-- reads as storm damage), the bushes sprawl more. Returns the Euler x, y angles (radians) for setFromEuler.
M.LEAN_DEG = 3.0
M.LEAN_DEG_CONIFER = 1.2
M.LEAN_DEG_BUSH = 5.0
local CONIFERS = { conifer = true, conifer_open = true, spruce = true, spruce_open = true, pine_eu = true,
  pine_eu_open = true, pine_west = true, pine_west_open = true, redwood = true, pine_maritime = true,
  snag_conifer = true, conifer_clump = true }
local BUSHES = { shrub = true, maquis = true, shrub_north = true, shrub_tropical = true, tro_understory = true,
  fern = true, desert_shrub = true, desert_shrub_hot = true, creosote = true }
function M.lean(group, rank)
  local maxDeg = CONIFERS[group] and M.LEAN_DEG_CONIFER or BUSHES[group] and M.LEAN_DEG_BUSH or M.LEAN_DEG
  if group == 'deadwood' or group == 'deadwood_tropical' then return 0, 0 end      -- (lying on the ground already)
  local u = frac(rank * 48611.27)
  local a = math.rad(maxDeg * u * u)
  local dir = 2 * math.pi * frac(rank * 70001.913)
  return a * math.cos(dir), a * math.sin(dir)
end

-- The variant of a group for an item of height h: those within 0.8 .. 1.25 of it (wider for the vegetation, above;
-- else 0.6 .. 1.6), picked by the item's rank; else the nearest. Returns shape, scale.
function M.pick(group, h, rank)
  local list = M.CATALOG[group] or M.CATALOG.deciduous
  if (clifftalus.enabled and clifftalus.isGroup(group)) then return clifftalus.pick(group, list, h, rank) end
  local vary = M.varies(group)
  if vary then
    local tri = frac(rank * 15485.863) + frac(rank * 32452.843) - 1.0      -- (-1, 1), most near 0
    h = h * (1.0 + M.HEIGHT_VARY * tri)
  end
  local cands = {}
  for _, range in ipairs(vary and M.VARIANT_WINDOWS or PROP_WINDOWS) do      -- near its size first, then wider
    cands = {}
    for _, v in ipairs(list) do
      if v[2] >= h * range[1] and v[2] <= h * range[2] then cands[#cands + 1] = v end
    end
    if #cands >= (vary and M.MIN_VARIANTS or 1) then break end
  end
  if #cands == 0 then
    local best, bd
    for _, v in ipairs(list) do
      local d = math.abs(math.log(v[2] / math.max(h, 0.1)))
      if not bd or d < bd then best, bd = v, d end
    end
    cands = { best }
  end
  local v = cands[math.floor(rank * 7919) % #cands + 1]
  return v[1], math.max(0.3, math.min(2.5, h / v[2]))
end

local GROUPS = { 'deciduous', 'conifer', 'shrub', 'rock' }
local releaseGhosts
local groupBand, bandCapsUpdate

-- A tile's items are one flat array of numbers, STRIDE numbers an item: { group, x, y, z, yaw, scale, height, rank, ... }
-- (server vegetation.tile_items; scale unused: M.pick scales by height). They were a table per item, and a forest holds
-- ~300k (Bodø, GitHub #66: 1.66 M before the tile cap): every garbage collection walks each one, and freeing a place's
-- items held a frame. In-game 2026-10-26, Green Ridge, Maryland (311k items in 138 tiles; same items placed): Lua heap
-- 176 -> 149 MB, a full collection 92-96 -> 76-78 ms, the longest garbage collection frame of a teleport away
-- 148-152 -> 37-38 ms. A server that knows the mod reads it (hello.vegFlat) sends the array itself ('flat'), kept as
-- decoded; rows ({ item }, ...: an older server's vegetation tiles, roads.py's street furniture) are packed into one
-- (M.flatten).
M.STRIDE = 8
local F_GROUP, F_X, F_Y, F_Z, F_YAW, F_SCALE, F_HEIGHT, F_RANK = 1, 2, 3, 4, 5, 6, 7, 8      -- (offsets in an item)
local HIDDEN = { 0, 0, 0, 0, 0, 1, 10, 2 }     -- an item never shown (rank 2): what a broken row becomes
local newTable = (function()
  local ok, f = pcall(require, 'table.new')
  return ok and f or function() return {} end
end)()
-- The flat arrays as LuaJIT FFI doubles where there is FFI: the same 8 bytes a number, but the garbage collector does
-- not walk them. As Lua tables the trees' tiles were ~59 MB of the game's ~220 MB Lua heap (Fells Point at speed,
-- 2026-11-07: LuaGC frames of 183 ms), every number of them looked at on each collection cycle.
local newDoubles = (function()
  local ok, ffi = pcall(require, 'ffi')
  if not ok or type(ffi) ~= 'table' or type(ffi.new) ~= 'function' then return nil end
  local okT = pcall(ffi.new, 'double[?]', 1)
  return okT and function(n) return ffi.new('double[?]', n + 1) end or nil     -- (+1: indexed from 1 as the tables)
end)()
M.FFI = newDoubles ~= nil

-- Pure: rows packed into a flat array (STRIDE numbers a row) and the number of rows. A missing yaw, scale, height or
-- rank is 0, 1, 10, 0 (as the rows were read); a row that is not a table or has no position is never shown (HIDDEN).
function M.flatten(rows, stride)
  local n, s = type(rows) == 'table' and #rows or 0, math.floor(tonumber(stride) or M.STRIDE)
  if s < M.STRIDE then s = M.STRIDE end
  local f = newDoubles and newDoubles(n * s) or newTable(n * s, 0)
  for i = 1, n do
    local r, b = rows[i], (i - 1) * s
    if type(r) ~= 'table' or not (r[F_X] and r[F_Y] and r[F_Z]) then r = HIDDEN end
    f[b + F_GROUP], f[b + F_X], f[b + F_Y], f[b + F_Z] = r[F_GROUP] or 0, r[F_X], r[F_Y], r[F_Z]
    f[b + F_YAW], f[b + F_SCALE], f[b + F_HEIGHT], f[b + F_RANK] = r[F_YAW] or 0, r[F_SCALE] or 1, r[F_HEIGHT] or 10,
      r[F_RANK] or 0
    if s > M.STRIDE and type(r) == 'table' then
      for j = M.STRIDE + 1, s do f[b + j] = type(r[j]) == 'number' and r[j] or 0 end
    end
  end
  return f, n
end

-- Pure: a flat array the server sent (hello.vegFlat: a decoded JSON array) as the tiles keep them (FFI doubles where
-- there is FFI) and its number of rows. A non-number is 0.
function M.packFlat(flat, stride)
  local len = type(flat) == 'table' and #flat or 0
  local n = math.floor(len / stride)
  if not newDoubles then return flat, n end
  local f = newDoubles(n * stride)
  for i = 1, n * stride do
    local v = flat[i]
    f[i] = type(v) == 'number' and v or 0
  end
  return f, n
end

-- Pure: the variant v's spelling of a shape path (0: itself).
function M.variant(shape, v)
  if not v or v <= 0 then return shape end
  return (shape:gsub('/([^/]+)$', '/' .. string.rep('./', v) .. '%1'))
end

-- Pure: a tile's shape variant from its key ("a:tx_ty" / "a:ptx_ty"): neighbours differ.
function M.tileVariant(key)
  local tx, ty = tostring(key):match('(%-?%d+)_(%-?%d+)$')
  if not tx then return 0 end
  return (tonumber(tx) * 3 + tonumber(ty) * 5) % math.max(M.SHAPE_VARIANTS, 1)
end

-- M.variant's spellings, made once (a gsub an item was ~16 % of the tree work's own Lua time, an offline drive)
local spellings = {}    -- shape -> { variant -> its spelling }
local function spelled(shape, v)
  local byV = spellings[shape]
  if not byV then byV = {}; spellings[shape] = byV end
  local s = byV[v]
  if not s then s = M.variant(shape, v); byV[v] = s; spellBase[s] = shape end
  return s
end

-- The spelling a row of a tile of variant v gets for shape (SPLIT_ITEMS): v, or the last one its population allows.
local function spellingFor(shape, v)
  if not v or v <= 0 then return 0 end
  local split = M.SPLIT_ITEMS or 0
  if split <= 0 then return v end
  return math.min(v, math.floor((basePop[shape] or 0) / split))
end

-- The shape (the tile's variant) and scale of a tile's row i (cached: M.pick makes tables).
local function shapeOf(t, i)
  local s = t.shapes[i]
  if s then return s, t.scales[i] end
  local f, b, sc = t.f, (i - 1) * t.s, nil
  local g = (t.groups or GROUPS)[f[b + F_GROUP] + 1] or 'deciduous'
  if g == 'signal_left' and leftSignalReady == nil then
    local ok, made = pcall(staticLeftSignal)
    leftSignalReady = ok and made or false
    if not leftSignalReady then log('W', 'beamngEarth.trees', 'left signal shape: ' .. tostring(made)) end
  end
  s, sc = M.pick(g, f[b + F_HEIGHT], f[b + F_RANK])
  if M.bareMap then s = M.bareMap(s, f[b + F_RANK]) end     -- (winter: baretrees.lua, nil otherwise)
  s = spelled(s, (M.ONE_SPELLING[g] or (g:sub(1, 5) == 'speed')) and 0 or spellingFor(s, t.variant))
  t.shapes[i], t.scales[i] = s, sc
  return s, sc
end

-- group: a sign's group (vienna_convention_speed_signs.lua, townsigns.lua) also makes a second item at the same spot
-- and scale, its body, and takes the collision. Only the first shape is counted in pop (allow's budget): the body is
-- shared by every sign, spelled in the tile's variant like the rest, so its population is split.
-- One matrix and two vectors for every item made (from Madderose's PR #41): createNewItem copies the transform into
-- the item, as the stock foliage scatter tool relies on (editor/toolUtilities/foliageScatter.lua reuses its pose and
-- vectors for every item it plants). A new MatrixF and two to five vec3 an item were garbage for the Lua collector,
-- thousands a second while a forest loads. Every item sets the whole rotation and the position: nothing of the item
-- before stays.
local itemMat, itemVec, itemPos = nil, nil, nil

-- Pure: the columns (x, y, z axes; 9 numbers) of an item turned by yaw (degrees counter-clockwise from +x, the
-- server's), then tilted by pitch (its x axis this many degrees above the horizontal) and roll (its y axis): a vine
-- group lying on the slope (server vegetation._vine_tilt, a tile of stride F_ROLL or more). Orthonormal, right-handed.
function M.tiltBasis(yaw, pitch, roll)
  local y, p, r = math.rad(yaw or 0), math.rad(pitch or 0), math.rad(roll or 0)
  local cy, sy = math.cos(y), math.sin(y)
  local fx, fy, fz = math.cos(p) * cy, math.cos(p) * sy, math.sin(p)
  local sx, sy2, sz = -math.cos(r) * sy, math.cos(r) * cy, math.sin(r)
  local d = sx * fx + sy2 * fy + sz * fz           -- (the side made square to the forward axis)
  sx, sy2, sz = sx - d * fx, sy2 - d * fy, sz - d * fz
  local l = math.sqrt(sx * sx + sy2 * sy2 + sz * sz)
  sx, sy2, sz = sx / l, sy2 / l, sz / l
  return fx, fy, fz, sx, sy2, sz, fy * sz - fz * sy2, fz * sx - fx * sz, fx * sy2 - fy * sx
end
local F_PITCH, F_ROLL = 9, 10      -- (a vegetation tile of stride 10: server vegetation.TILT_STRIDE)

-- Columns c (0-2) of a basis into the item matrix, turned by a geotile's placement rotation r (nil: none).
local function setBasis(m, r, b)
  for c = 0, 2 do
    local vx, vy, vz = b[1 + 3 * c], b[2 + 3 * c], b[3 + 3 * c]
    if r then
      vx, vy, vz = r[1] * vx + r[2] * vy + r[3] * vz, r[4] * vx + r[5] * vy + r[6] * vz, r[7] * vx + r[8] * vy + r[9] * vz
    end
    itemVec:set(vx, vy, vz); m:setColumn(c, itemVec)
  end
end
local basis9 = { 0, 0, 0, 0, 0, 0, 0, 0, 0 }      -- (reused: no table an item)

local function makeItem(fd, t, i, shape, sc, solid, group, variant)
  local d = itemType(shape, vienna.faceSolid(group, townsigns.faceSolid(group, solid)))
  if not d then M.errors = M.errors + 1; return nil end
  if not itemMat then itemMat, itemVec, itemPos = MatrixF(true), vec3(0, 0, 0), vec3(0, 0, 0) end
  local m = itemMat
  -- setFromEuler turns clockwise (the engine's headings): a row's yaw (counter-clockwise from +x, the server's) is
  -- given negated. Positive, every prop was mirrored about the x axis: doors on north-south walls backwards, on
  -- diagonal walls askew, benches and lamps turned (read back in-game 2026-10-17: rows at 141.6 rendered at -141.6)
  local f, b = t.f, (i - 1) * t.s
  local yawAdd = 0
  if t.geo then             -- (made where the tile's placement put it when its first items were made: madePl)
    local x, y, z = geotile.apply(t.madePl, f[b + F_X], f[b + F_Y], f[b + F_Z])
    itemPos:set(x, y, z)
    yawAdd = t.madeYaw or geotile.yawOf(t.madePl)
    t.madeYaw = yawAdd
  else
    itemPos:set(f[b + F_X], f[b + F_Y], f[b + F_Z])
  end
  if t.s >= 17 and type(f[b + 17]) == 'number' then
    -- Guardrails carry their orthonormal world-space basis; local X follows the road chord. (A geotile's: in its
    -- frame, turned by its placement's rotation.)
    for j = 1, 9 do basis9[j] = f[b + 8 + j] end
    setBasis(m, t.geo and t.madePl and t.madePl.r, basis9)
    m:setPosition(itemPos)
  elseif t.s >= F_ROLL and (f[b + F_PITCH] ~= 0 or f[b + F_ROLL] ~= 0) then
    -- A vine group on the slope (its pitch and roll, server vegetation._vine_tilt): its basis from the server's yaw,
    -- in the tile's frame (a geotile's turned by its placement, as the guardrails').
    basis9[1], basis9[2], basis9[3], basis9[4], basis9[5], basis9[6], basis9[7], basis9[8], basis9[9] =
      M.tiltBasis(f[b + F_YAW], f[b + F_PITCH], f[b + F_ROLL])
    setBasis(m, t.geo and t.madePl and t.madePl.r, basis9)
    m:setPosition(itemPos)
  else
    -- Existing props use a flat yaw (counter-clockwise in server coordinates). The vegetation leans a little (M.lean).
    local lx, ly = 0, 0
    if M.varies(group) then lx, ly = M.lean(group, f[b + F_RANK]) end
    itemVec:set(lx, ly, -math.rad(f[b + F_YAW] + yawAdd))
    m:setFromEuler(itemVec)
    m:setPosition(itemPos)
  end
  local ok, it = pcall(function() return fd:createNewItem(d, m, sc) end)
  if not ok then M.errors = M.errors + 1; return nil end
  local body = vienna.body(group) or townsigns.body(group)
  if body then
    local pair = vienna.addBody(fd, it, spelled(body, variant), m, sc, solid, itemType)
    if pair then it = pair else M.errors = M.errors + 1 end
  end
  M.made = M.made + 1
  if M.onKeepupItem then M.onKeepupItem(t, i, group, itemPos.x, itemPos.y) end   -- (keepup.lua, debug)
  pop[shape] = (pop[shape] or 0) + 1
  local b = spellBase[shape] or shape
  basePop[b] = (basePop[b] or 0) + 1
  return it
end

local function removeItem(fd, it, shape)
  if not vienna.remove(fd, it) then pcall(function() fd:removeItem(it) end) end
  M.removed = M.removed + 1
  if shape then
    pop[shape] = math.max((pop[shape] or 1) - 1, 0)
    local b = spellBase[shape] or shape
    basePop[b] = math.max((basePop[b] or 1) - 1, 0)
  end
end

-- This frame's shapes: may an item of this shape change now? (see SHAPE_ITEMS_PER_FRAME)
-- A shape's first items in a session cost far more than its population: the engine loads the shape and instances its
-- materials in that frame's tick (a Manhattan drive on the Windows test PC, 2026-11-03: tree frames making 5-740
-- items of new door / hydrant / sign / tree variants took the tick 75-255 ms, the shapes' items almost none). New
-- shapes (never made this session) come NEW_SHAPES_PER_FRAME a frame at most; any number only while the world fills
-- after a teleport or at the level's start (update's fill: the player expects that wait) or with no frame budget
-- (tools). A stop used to lift the cap too (the governor's loading frames cover standing still), and a parked player
-- sees every hitch: the far clump shapes' first loads landed several in single frames while slow (a Napa session,
-- 2026-11-10: repeated 104-356 ms hitches, tree passes of +24 items; PR #1128 by SwimmingRemy).
M.NEW_SHAPES_PER_FRAME = 2
-- ... and NEW_SHAPES_FILL a pass in a fill (it was any number: the Steam Deck's warm level load had passes of 4-7 new
-- shapes, 100-384 ms of the engine's tick each, 2026-11-13); the cover's warm-up shares it (WARM_PER_PASS)
M.NEW_SHAPES_FILL = 3
local touched, touchedItems, newShapes = {}, 0, 0
local frameWork = { { made = 0, removed = 0, shapes = 0, items = 0, new = 0, forests = 0 },
  { made = 0, removed = 0, shapes = 0, items = 0, new = 0, forests = 0 } }     -- the last two passes' (M.frameWork)
local workMade, workRemoved = 0, 0
-- The last two passes' work ([1] the last): items made / removed, shapes touched and their items in the level, shapes
-- new this session, Forests made.
function M.frameWork() return frameWork end
local newShapeCap = math.huge
local everMade = {}     -- shape -> true once it had items this session (the engine keeps it loaded)
local everN = 0         -- (its count)
local function allow(shape)
  if touched[shape] then return true end
  local n = pop[shape] or 0
  local new = not everMade[shape]
  if next(touched) ~= nil and (touchedItems + n > M.SHAPE_ITEMS_PER_FRAME
      or (new and newShapes >= newShapeCap)) then return false end
  touched[shape], touchedItems = true, touchedItems + n
  if new then everMade[shape], newShapes, everN = true, newShapes + 1, everN + 1 end
  return true
end

-- A tile's items as a flat array (STRIDE numbers each, or more: stride), shown from the next update on.
-- The largest effective cap (M.capsNow) among a tile's groups: addTile's t.maxCap, and again for every tile at a
-- propDistance change (setPropDistance), so the quick reject measures against the caps in force.
function M.tileMaxCap(t)
  local mc, caps = 0, M.capsNow
  local names = t.groups or GROUPS
  for i = 1, #names do
    local c = caps[names[i]]
    if c and c > mc then mc = c end
  end
  return mc
end

local function addTile(anchorId, tileKey, flat, stride, groups, geo, count)
  local key = geo and ('g:' .. tostring(tileKey)) or (anchorId .. ':' .. tostring(tileKey))
  local old = tiles[key]
  local tx, ty = tostring(tileKey):match('(%-?%d+)_(%-?%d+)$')
  -- (the shape cache is the items': every message brings items of its own)
  local t = { anchor = anchorId, sourceKey = tostring(tileKey), f = flat, s = stride, n = count or math.floor(#flat / stride),
    groups = type(groups) == 'table' and groups or nil,
    made = old and old.made or {}, solid = old and old.solid or {}, near = old and old.near,
    shapes = {}, scales = {},
    madeShape = old and old.madeShape or {}, shown = old and old.shown or 0, forestId = old and old.forestId or nil,
    variant = M.tileVariant(key), cx = (tonumber(tx) or 0) * 256 + 128, cy = (tonumber(ty) or 0) * 256 + 128, drop = false }
  if geo then
    -- (its items as made so far stay where they were made: madePl, the Forest's move since in t.moved)
    t.geo, t.frame, t.pivot, t.half = true, geo.frame, geo.pivot, 128
    t.pl = geo.pl
    t.madePl = old and old.madePl or geo.pl
    t.moved = old and old.moved or nil
    M.placeGeo(t)
  end
  t.id = key
  t.furn = tostring(tileKey):match('^[pg]g%d') ~= nil or tostring(tileKey):match('^p') ~= nil  -- (street furniture, rails)
  -- the largest cap among its groups (the pass's quick reject: beyond it, band cannot change);
  -- every cap is registered at module load, before any tile arrives (town signs' 400 m comes with road tiles,
  -- always under the rings' largest finite boundary)
  t.maxCap = M.tileMaxCap(t)
  -- (the pass's quick-reject flag starts nil for every payload: t.farScan is set only when this payload's row
  -- pass completes, so a tile sent again under the same key - new rows, the old Forest items kept - is always
  -- scanned again and the new rows applied, not skipped with the previous payload's flag)
  setTile(key, t)
  dirty = true
  if M.onKeepupTile then M.onKeepupTile(key, t) end       -- (keepup.lua: a debug recorder, off unless a tool starts it)
end

-- Pure-ish: a geotile's centre and half size in the current placement (t.pl), for the distances.
function M.placeGeo(t)
  local z, x, y = geotile.parse(t.key or '')
  local cx, cy = geotile.apply(t.pl, 0, 0, t.pivot)
  t.cx, t.cy = cx, cy
  if z and t.anchorObj then
    local q = geotile.quad(t.anchorObj, z, x, y)
    local hx = 0
    for _, c in ipairs(q) do hx = math.max(hx, math.abs(c[1] - cx), math.abs(c[2] - cy)) end
    t.half = hx
  end
end

-- A geotile's placement into anchor a.
local function geoPlacement(frame, a, pivot)
  return geotile.placement(frame, a, 0, 0, pivot)
end
M.geoPlacement = geoPlacement

-- A 'veg_tile' message: { anchorId, key, path, n }. Returns the tile's data (its ambience: ambience.lua).
function M.onTile(msg, currentAnchor, anchorObj, far)
  local isGeo = geotile.isKey(msg.key)
  if isGeo then
    if not anchorObj or type(msg.path) ~= 'string' then return end
  elseif msg.anchorId ~= currentAnchor or type(msg.path) ~= 'string' then return end
  -- the file's JSON in the message (server staging.inline_json: Windows' first read of a file the server just wrote took
  -- up to 0.5 s in the frame), else the file: { groups, stride, flat } (hello.vegFlat), or { groups, items } (rows)
  local ok, data = true, msg.data
  if type(data) ~= 'table' then ok, data = pcall(jsonDecode, readFile(msg.path) or '') end
  local stride = type(data) == 'table' and tonumber(data.stride)
  local geo = nil
  if isGeo and ok and type(data) == 'table' then
    local frame = geotile.frameOf({ frame = msg.frame or data.frame, key = msg.key })
    local pivot = tonumber(msg.pivot) or tonumber(data.pivot) or 0
    if not frame then M.errors = M.errors + 1; return end
    geo = { frame = frame, pivot = pivot, pl = geoPlacement(frame, anchorObj, pivot) }
  end
  if ok and type(data) == 'table' and type(data.flat) == 'table' and stride and stride >= M.STRIDE
      and stride == math.floor(stride) then
    local flat, count = M.packFlat(data.flat, stride)
    addTile(msg.anchorId, msg.key, flat, stride, data.groups, geo, count)
  elseif ok and type(data) == 'table' and type(data.items) == 'table' then
    local flat, count = M.flatten(data.items, M.STRIDE)
    addTile(msg.anchorId, msg.key, flat, M.STRIDE, data.groups, geo, count)
  else
    M.errors = M.errors + 1
    return
  end
  if geo then
    local t = tiles['g:' .. tostring(msg.key)]
    t.key, t.anchorObj = msg.key, anchorObj
    t.vegFar = far or nil
    M.placeGeo(t)
    -- the ambience's nodes (x, y, z, depth, size, count rows) placed into this anchor's world (ambience.lua)
    if type(data.audio) == 'table' then
      local a, out = data.audio, {}
      for i = 1, #a - 5, 6 do
        local x, y, z = geotile.apply(geo.pl, a[i], a[i + 1], a[i + 2])
        out[i], out[i + 1], out[i + 2], out[i + 3], out[i + 4], out[i + 5] = x, y, z, a[i + 3], a[i + 4], a[i + 5]
      end
      data = { audio = out, biome = data.biome, geo = { cx = t.cx, cy = t.cy } }
    end
  end
  return data
end

-- Rows of a tile ({ { group, x, y, z, yaw, scale, height, rank }, ... }): an older server's vegetation tile, a road
-- tile's street furniture (roads.lua, key "p<tx>_<ty>").
function M.onRows(anchorId, tileKey, rows, groups, stride)
  stride = math.floor(tonumber(stride) or M.STRIDE)
  if stride < M.STRIDE then stride = M.STRIDE end
  local flat, count = M.flatten(rows, stride)
  addTile(anchorId, tileKey, flat, stride, groups, nil, count)
end

-- Rows of a road geotile (roads.lua: its street furniture 'p<key>', guard rails 'g<key>'), in the tile's frame
-- (frame: its anchor object, pivot), placed into anchor a as the vegetation's geotiles are (and with them at a rebase:
-- M.transform). Dropped with M.dropKey('g:' .. tileKey).
function M.onGeoRows(tileKey, gkey, rows, groups, stride, frame, pivot, a)
  if not frame or not a then return end
  stride = math.floor(tonumber(stride) or M.STRIDE)
  if stride < M.STRIDE then stride = M.STRIDE end
  local geo = { frame = frame, pivot = pivot or 0, pl = geoPlacement(frame, a, pivot or 0) }
  local flat, count = M.flatten(rows, stride)
  addTile(nil, tileKey, flat, stride, groups, geo, count)
  local t = tiles['g:' .. tostring(tileKey)]
  t.key, t.anchorObj = gkey, a
  M.placeGeo(t)
end

-- The tile "anchorId:key" goes (roads.lua's furniture).
function M.dropKey(key)
  local t = tiles[key]
  if t then t.drop = true; dirty = true end
end

-- A 'veg_drop' message: the tile's items go.
function M.onDrop(msg)
  local t = tiles[(geotile.isKey(msg.key) and 'g' or msg.anchorId) .. ':' .. tostring(msg.key)]
  if t then t.drop = true; dirty = true end
end

local function threshold(d)
  for _, r in ipairs(M.RINGS) do
    if d <= r[1] then return r[2] end
  end
  return 0
end

-- The rank tile t shows below at distance d: threshold(d), lowered to keep it within M.TILE_CAP (the cap-th lowest
-- of its rows' ranks: exact whatever share of the area's items the server sent, vegetation.TILE_ROWS_MAX).
-- The ranks are those of the rows shown at that side of CLUMP_M: within it every row but the far clumps (FAR_ONLY),
-- beyond it every row but the trees they stand for (a negative scale).
local function tileThreshold(d, t)
  -- (a far forest ring tile nearer than the tree tiles' reach: hidden, the trees there are the vegetation tiles')
  if t.vegFar and d < M.TILE_SEND_M * M.distanceScale() then return 0 end
  local want = threshold(d)
  local n = t.n or 0
  for _, r in ipairs(M.TILE_CAP) do
    if d <= r[1] then
      if n <= r[2] then return want end
      local far = d > M.CLUMP_M
      local rk = far and t.ranksFar or t.ranksNear
      if not rk then
        local f, s, names, m = t.f, t.s, t.groups or GROUPS, 0
        rk = newTable(n, 0)
        for i = 1, n do
          local b = (i - 1) * s
          local g = names[f[b + F_GROUP] + 1]
          local out = far and f[b + F_SCALE] < 0 or not far and g ~= nil and M.FAR_ONLY[g]
          if not out then m = m + 1; rk[m] = f[b + F_RANK] end
        end
        table.sort(rk)
        if far then t.ranksFar = rk else t.ranksNear = rk end
      end
      if #rk <= r[2] then return want end
      return math.min(want, rk[r[2] + 1])
    end
  end
  return want
end
M.tileThreshold = tileThreshold

-- M.suppress(group, x, y) -> true hides that item (set by navgraph.lua); M.refresh(group) re-runs the rows of every
-- tile with an item of that group (every tile without one) after it changes. navgraph applies its signals every time
-- its graph changes, a few times a minute while driving: all 5,300 tiles of a drive through LA rescanned each time
-- kept the tree passes at their time limit, the new tiles' trees waiting behind (2026-11-02).
M.suppress = nil
-- M.hiders[name](group, x, y, anchor) -> true hides one too, for the other modules that need it (townsigns.lua: the
-- trees in front of a town sign), each under its own name; M.refreshNear re-runs the rows of the tiles near a spot
-- that changed.
M.hiders = {}
local function hidden(g, x, y, anchor, t, z)
  -- (M.suppress takes the anchor's world: navgraph's switchable heads. A geotile's items are in its own frame: placed
  -- first, else its static boom never matched the head that stands for it and both stood side by side, the user's
  -- report 21 at Fells Point, 2026-11-12, "Double traffic light")
  if M.suppress then
    local sx, sy = x, y
    if t and t.geo and t.pl then sx, sy = geotile.apply(t.pl, x, y, z or 0) end
    if M.suppress(g, sx, sy) then return true end
  end
  for _, fn in pairs(M.hiders) do
    if fn(g, x, y, anchor) then return true end
  end
  return false
end
-- Pure but for its cache (t.hasGroup): does tile t hold an item of group g?
function M.tileHasGroup(t, g)
  t.hasGroup = t.hasGroup or {}
  local has = t.hasGroup[g]
  if has == nil then
    has = false
    local names, f, s = t.groups or GROUPS, t.f, t.s
    local gi = nil
    for i, name in ipairs(names) do if name == g then gi = i - 1 end end
    if gi ~= nil and f and s then
      for i = 1, t.n or 0 do
        if f[(i - 1) * s + F_GROUP] == gi then has = true; break end
      end
    end
    t.hasGroup[g] = has
  end
  return has
end
function M.refresh(group)
  for _, t in pairs(tiles) do
    if group == nil or M.tileHasGroup(t, group) then t.pending, t.scan = true, nil end   -- (every row again)
  end
  dirty = true
end
-- The anchor's tiles (256 m squares) that reach within r (m) of (x, y): their rows looked at again.
function M.refreshNear(anchor, x, y, r)
  for _, t in pairs(tiles) do
    if t.anchor == anchor and math.abs(t.cx - x) <= 128 + r and math.abs(t.cy - y) <= 128 + r then
      t.pending, t.scan = true, nil
    end
  end
end

-- Which of the capped groups a tile at distance d still shows (changes re-run its rows).
-- (GROUP_MAX_M's caps, largest first, in bandCaps: made again at each pass, as the speed signs add their groups; a
-- pairs() over its ~50 entries for each of 5,500 tiles was a third of a pass, 2026-11-02)
local bandCaps = {}
bandCapsUpdate = function()
  local n = 0
  for _, cap in pairs(M.GROUP_MAX_M) do n = n + 1; bandCaps[n] = cap end
  for i = n + 1, #bandCaps do bandCaps[i] = nil end
  table.sort(bandCaps, function(a, b) return a > b end)
end
-- (propDistance far / farther: the same list from the effective caps, swapped in by setPropDistance; 'normal' keeps
-- the function above. Sorted after, so pairs' order does not matter)
M._bandCapsBase = bandCapsUpdate
M._bandCapsScaled = function()
  local caps, n = M.capsNow, 0
  for g in pairs(M.GROUP_MAX_M) do n = n + 1; bandCaps[n] = caps[g] end
  for i = n + 1, #bandCaps do bandCaps[i] = nil end
  table.sort(bandCaps, function(a, b) return a > b end)
end
-- (tests: the band function in use, and its list made now)
function M.bandCapsFn() return bandCapsUpdate end
function M.bandCapsNow()
  bandCapsUpdate()
  local out = {}
  for i = 1, #bandCaps do out[i] = bandCaps[i] end
  return out
end

-- The prop draw distance (settings propDistance: 'normal', 'far', 'farther'). An unknown or unchanged level: false.
-- Otherwise the effective caps (M.capsNow) are made once: at 'normal' GROUP_MAX_M itself; else a table holding
-- each M.PROP_CLASS group's scaled cap (M.propCap) and reading every other group through to GROUP_MAX_M, an uncapped
-- one nil as before. The band list's function follows, every tile's quick-reject radius (t.maxCap) is made again,
-- and every tile's rows are looked at again (M.refresh: the pass then sets t.farScan from the new radius). No
-- collision rebuild is asked: a lowering's removals go as any removal does today (fable-r4 addendum A2's fallback).
function M.setPropDistance(level)
  if M.PROP_RANK[level] == nil or level == M.propDistance then return false end
  local caps = M.GROUP_MAX_M
  if level ~= 'normal' then
    caps = setmetatable({}, { __index = M.GROUP_MAX_M })
    local scale = M.PROP_SCALE[level] or {}
    for g, class in pairs(M.PROP_CLASS) do
      local f, base = scale[class] or 1.0, M.GROUP_MAX_M[g]
      if base and f ~= 1.0 then caps[g] = M.propCap(base, f) end
    end
  end
  M.capsNow, M.propDistance = caps, level
  bandCapsUpdate = level == 'normal' and M._bandCapsBase or M._bandCapsScaled
  bandCapsUpdate()
  for _, t in pairs(tiles) do t.maxCap = M.tileMaxCap(t) end
  M.refresh()
  return true
end
groupBand = function(t, d)
  if bandCaps[1] == nil then bandCapsUpdate() end
  local k = d > M.CLUMP_M and 0.5 or 0      -- (the far clumps' side: caps are whole metres)
  for i = 1, #bandCaps do
    local cap = bandCaps[i]
    if d > cap then break end
    k = k + cap
  end
  return k
end

-- Origin rebase (core.lua finishRebase): each shown tile's Forest takes the rebase's transform (p_new = R*p + t), so
-- its items show where they belong in the new frame at once, and the tile stays as a "ghost" until the new anchor's
-- tiles over it are filled (or it is GHOST_FAR_M behind, or GHOST_MAX_S). Before, every tree went at the
-- rebase and came back over ~25 s (2026-10-17, the user: "trees take several seconds to regenerate after a rebase").
-- A Forest's transform moves its items' rendering but not their collision (probe 2026-10-17: castRayStatic still hit
-- the old spot), which stays in the old frame's place, ~15 km from the player after a rebase, until the ghost goes.
-- A ghost also goes once it is farther from the player than GHOST_FAR_M (the server's vegetation DROP_M: where its tile
-- would have been dropped anyway) or after GHOST_MAX_S. (Not after a quiet spell without new tiles: at 90 mph the new
-- anchor's first tiles took longer and every tree went, 2026-10-17 salt flats.)
M.GHOST_MAX_S = 120
M.GHOST_FAR_M = 1536
M.GHOST_FAR_WAIT_S = 2

function M.transform(xf, geodesy, newAnchor)
  local bx, by, bz, bw = xf:beamngQuat()
  local any = false
  for _, t in pairs(tiles) do
    if t.geo and not t.drop and newAnchor then
      M.replaceGeo(t, newAnchor)
    elseif t.geo then
      t.drop = true; dirty = true       -- (no anchor to place it in: the server sends it again)
    elseif not t.drop then
      local q = t.fq or { 0, 0, 0, 1 }
      local x, y, z, w = geodesy.quatMul(q[1], q[2], q[3], q[4], bx, by, bz, bw)
      t.fq = { x, y, z, w }
      local o = t.ft or { 0, 0, 0 }
      local ox, oy, oz = xf:apply(o[1], o[2], o[3])
      t.ft = { ox, oy, oz }
      local f = t.forestId and scenetree.findObjectById(t.forestId)
      if f then f:setPosRot(ox, oy, oz, x, y, z, w) end
      t.cx, t.cy = xf:apply(t.cx, t.cy, 0)
      t.ghost = true
      t.pending = false
      any = true
    end
  end
  if any then ghostSince = stopwatch.new(); dirty = true end
end

-- A geotile into anchor a's world: its Forest takes the move from where its items were made (madePl) to the new
-- placement (the drawing at once); a tile that must collide is flushed and made again there (update).
function M.replaceGeo(t, a)
  t.anchorObj = a
  t.pl = geoPlacement(t.frame, a, t.pivot)
  M.placeGeo(t)
  local f = t.forestId and scenetree.findObjectById(t.forestId)
  if next(t.made) == nil then
    t.madePl, t.madeYaw, t.moved = t.pl, nil, nil       -- (nothing made yet: made at the new placement)
    if f then f:setPosRot(0, 0, 0, 0, 0, 0, 1) end
  else
    local d = geotile.between(t.madePl, t.pl)
    local x, y, z, w = d:beamngQuat()
    t.moved = { d.t[1], d.t[2], d.t[3], x, y, z, w }
    if f then f:setPosRot(d.t[1], d.t[2], d.t[3], x, y, z, w) end
  end
  t.pending = true
  M.geoMoved = M.geoMoved + 1
  dirty = true
end

-- A teleport's new anchor (core.lua commitTeleport): the geotiles here placed into its world (the server drops the far
-- ones; a teleport near keeps what is around).
function M.reanchor(a)
  for _, t in pairs(tiles) do
    if t.geo and not t.drop and a then M.replaceGeo(t, a) end
  end
end

-- Ghost tiles whose square the current anchor's filled tiles cover go (emptied by update's first loop).
releaseGhosts = function(anchorId, player)
  if not ghostSince then return end
  local all = ghostSince() > M.GHOST_MAX_S * 1000
  local done = {}
  if not all then
    for _, t in pairs(tiles) do
      if (t.anchor == anchorId or t.geo) and not t.ghost and not t.drop then
        local ok = not t.pending and (t.shown or 0) > 0
        local h = t.geo and t.half or 128
        for gx = math.floor((t.cx - h) / 256), math.floor((t.cx + h - 1e-6) / 256) do
          for gy = math.floor((t.cy - h) / 256), math.floor((t.cy + h - 1e-6) / 256) do
            local k = gx .. '_' .. gy
            done[k] = (done[k] ~= false) and ok
          end
        end
      end
    end
  end
  local left = false
  for _, t in pairs(tiles) do
    if t.ghost and not t.drop then
      local ok = all
      if not ok and player and ghostSince() > M.GHOST_FAR_WAIT_S * 1000 then     -- (roads.lua GHOST_FAR_WAIT_S)
        local dx = math.max(math.abs(player.x - t.cx) - 128, 0)
        local dy = math.max(math.abs(player.y - t.cy) - 128, 0)
        ok = dx * dx + dy * dy > M.GHOST_FAR_M * M.GHOST_FAR_M      -- (a disc, as the server's drop: roads.tiles_near)
      end
      if not ok then
        ok = true
        for gx = math.floor((t.cx - 128) / 256), math.floor((t.cx + 128 - 1e-6) / 256) do
          for gy = math.floor((t.cy - 128) / 256), math.floor((t.cy + 128 - 1e-6) / 256) do
            if not done[gx .. '_' .. gy] then ok = false end
          end
        end
      end
      if ok then t.drop = true else left = true end
    end
  end
  if not left then ghostSince = nil end
end

-- Every frame: tiles of other anchors and dropped ones emptied, the others filled / thinned to their
-- distance's rank, M.PER_FRAME items at most.
-- Tree work every EVERY_N-th frame, N times the items: a frame with any Forest change costs the engine's tick a few
-- ms whatever the count (2026-10-15, 100 mph forest drive: tick 3.5 -> 1.65 ms a frame on average, 50 -> 54 fps)
M.EVERY_N = 3
local frameN = 0
-- A pass with nothing to do is skipped (the user, 2026-10-28: "the game speed/time is inconsistent"): it still sorted
-- every tile by distance and ranked each (1331 tiles in Baltimore: ~2.5 ms of Lua and its garbage every third frame,
-- the frame-to-frame swing the engine's smoothed time step turned into game speed pulsing +-25 % over 0.25 s). A pass
-- runs when a tile came, went or waits (dirty), the car or the view moved RECHECK_M since the last one, another car's
-- trees are near (foci) or RECHECK_S went by.
M.RECHECK_M = 5
M.RECHECK_S = 1.0
-- (dirty, lastPass: declared with the tiles, which set them)
-- view: the camera's {x, y} when it is away from the car (core: VIEW_AWAY_M), else nil: what is shown follows what the
-- player looks at, the colliding items stay round the car (the user, 2026-10-20: "the LODs still all follow the car").
-- frameMs: this frame's Lua time for the tree work (default FRAME_MS); 0: none this frame (core: the governor's heavy
-- frame or the quiet frames round it), the batch waits for the next frame.
-- fill: the world is filling after a teleport or at the level's start (core): new shapes load without the
-- NEW_SHAPES_PER_FRAME cap, as many first loads a frame as the pass meets. nil: the old rule (the loading frame budget
-- lifts the cap), for callers that do not say.
-- The loading cover's shape warm-up (fill passes): a tree pass that finished its near work loads the shapes the other
-- tiles' rows will need, WARM_PER_PASS a pass, one item each in a Forest of its own far under the car (kept: the
-- engine keeps a shape loaded while it has items). A shape's first items cost the engine's tick 10-200 ms on a Steam
-- Deck (a species' first: its materials too, 60-90 ms), one new shape a frame outside the cover: the ~30 frames of
-- 50-400 ms Ticking after every load and teleport, as the tiles farther out came in (game perf report 2026-11-12,
-- #1). Warmed in the cover, the later tiles find their shapes loaded.
M.WARM_PER_PASS = 3       -- (less the pass's own new shapes)
M.WARM_DEPTH_M = 1500
M.warmed = 0
local warmForestId = nil
-- Each warm item at a spot of its own, WARM_GRID_M apart on a WARM_GRID_N square grid round the point: every item at one
-- point made the engine's forest cell split without end (211 saved shapes warmed at (0, 0, -1500) at a level's start:
-- the main thread spun in the forest insert and grew to 28-39 GB, the game killed by the OOM killer; 105 loaded fine,
-- the texkeep soak 2026-11-14).
M.WARM_GRID_M, M.WARM_GRID_N = 3.0, 24
local warmK = 0
local function warmItem(sh, player)
  local f = warmForestId and scenetree.findObjectById(warmForestId)
  if not f then
    if newForests >= M.FORESTS_PER_FRAME then return false end
    f = newForest()
    warmForestId = f:getID()
  end
  if not everMade[sh] then everN = everN + 1 end
  everMade[sh] = true
  newShapes = newShapes + 1
  local d = itemType(sh, false)
  if not d then return true end
  if not itemMat then itemMat, itemVec, itemPos = MatrixF(true), vec3(0, 0, 0), vec3(0, 0, 0) end
  itemVec:set(0, 0, 0)
  itemMat:setFromEuler(itemVec)
  local k = warmK % (M.WARM_GRID_N * M.WARM_GRID_N)
  warmK = warmK + 1
  itemPos:set((player.x or 0) + (k % M.WARM_GRID_N) * M.WARM_GRID_M,
    (player.y or 0) + math.floor(k / M.WARM_GRID_N) * M.WARM_GRID_M, (player.z or 0) - M.WARM_DEPTH_M)
  itemMat:setPosition(itemPos)
  local fd = f:getData()
  if fd and pcall(function() return fd:createNewItem(d, itemMat, 1) end) then M.warmed = M.warmed + 1 end
  return true
end
-- (true: every tile's shapes are loaded or warmed)
local function warmShapes(player, limit, elapsed)
  local n = newShapes
  for li = 1, #tileList do
    local t = tiles[tileList[li]]
    if not t.warmed and not t.drop then
      local names, f, s = t.groups or GROUPS, t.f, t.s
      for i = t.warmFrom or 1, t.n do
        if i % CHECK_ROWS == 0 and elapsed() > limit then t.warmFrom = i; return false end
        local g = names[f[(i - 1) * s + F_GROUP] + 1]
        if g and M.CATALOG[g] and not M.groupOff[g] then
          local sh = shapeOf(t, i)
          if not everMade[sh] then
            if n >= M.WARM_PER_PASS or not warmItem(sh, player) then t.warmFrom = i; return false end
            n = n + 1
          end
        end
      end
      t.warmed, t.warmFrom = true, nil
    end
  end
  return true
end

-- The shapes of the last session, warmed at the level's start (prewarmSaved: core's onLevelStart, under the game's
-- loading screen): a level loaded again starts where it was left (places.lua), so its trees are mostly the last
-- session's shapes, and their first loads (a species' first on a Steam Deck 50-80 ms of the tick each, materials and
-- all: 51 shapes, ~28 frames of 100-450 ms in a warm Fells Point load's cover, 2026-11-13) come there instead.
-- Saved (saveShapes) when the set grew, SHAPES_SAVE_S apart at most, and at the level's end; catalogue shapes only.
M.SHAPES_FILE = '/settings/beamngEarth_treeshapes.json'
M.SHAPES_MAX = 400
M.SHAPES_SAVE_S = 60
local savedN, saveClock = 0, nil
function M.saveShapes(force)
  if everN == savedN or not (writeFile and jsonEncode) then return false end
  if not force and saveClock and saveClock() < M.SHAPES_SAVE_S * 1000 then return false end
  local list = {}
  for sh in pairs(everMade) do list[#list + 1] = sh end
  table.sort(list)
  while #list > M.SHAPES_MAX do list[#list] = nil end
  savedN, saveClock = everN, stopwatch.new()
  return (pcall(writeFile, M.SHAPES_FILE, jsonEncode({ v = 1, shapes = list })))
end
local catalogued = nil      -- shape (any spelling, unspelled) -> true for the CATALOG's
local function inCatalog(sh)
  if not catalogued then
    catalogued = {}
    for _, list in pairs(M.CATALOG) do for _, e in ipairs(list) do catalogued[e[1]] = true end end
  end
  local base = (sh:gsub('/%./', '/'):gsub('/%./', '/'):gsub('/%./', '/'))
  if catalogued[base] then return true end
  -- winter's bare copies while winter is on (baretrees.lua), the ones still there (the folder is the game build's)
  return M.bareMap ~= nil and base:sub(1, 31) == '/temp/beamngEarth/shapes/bare_v' and FS ~= nil
    and FS:fileExists(base) == true
end
-- Returns the shapes warmed.
function M.prewarmSaved()
  if not (readFile and jsonDecode) then return 0 end
  local ok, d = pcall(function() return jsonDecode(readFile(M.SHAPES_FILE) or '') end)
  if not ok or type(d) ~= 'table' or type(d.shapes) ~= 'table' or not setup() then return 0 end
  newForests = 0
  local n, at = 0, { x = 0, y = 0, z = 0 }
  for i, sh in ipairs(d.shapes) do
    if i > M.SHAPES_MAX then break end
    if type(sh) == 'string' and not everMade[sh] and inCatalog(sh) then
      if not warmItem(sh, at) then break end
      n = n + 1
    end
  end
  savedN = everN          -- (nothing new to save for these)
  return n
end

-- The loading cover selects the larger spare pool independently of the shape fill and frame budget.
function M.spareWanted(frameMs, cover)
  if frameMs == nil then return M.POOL_SPARE end
  return cover and math.max(M.POOL_SPARE, M.POOL_SPARE_CALM) or M.POOL_SPARE_DRIVE
end

local function topUpPool(frameMs, cover, elapsed)
  if #pool < M.spareWanted(frameMs, cover) and (frameMs or M.FRAME_MS) - elapsed() >= FOREST_CREATE_MS then
    pool[#pool + 1] = newForest():getID()
  end
end

-- Wait for solid ground and the supporting cliff, including after rebases.
function M.cliffGroundReady(t, i, support)
  -- All rocks in a tile share the same cliff pieces. Their presence cannot change
  -- during this synchronous Forest pass; retry on the next pass after imports.
  local pieces = support and support[t]
  if pieces == nil then
    local source = t.key or (t.sourceKey or ''):gsub('^t', '')
    pieces = require('beamngEarth/roads').cliffPiecesReady(source, t.anchor)
    if support then support[t] = pieces end
  end
  if not pieces then return false end
  local b = (i-1)*t.s
  local x, y, z = t.f[b+F_X], t.f[b+F_Y], t.f[b+F_Z]
  if t.geo then x, y, z = geotile.apply(t.pl, x, y, z) end
  local radius = math.max(2, tonumber(t.f[b+F_HEIGHT]) or 2)
  local ground = require('beamngEarth/terrainpatch')
  if not ground.groundReady(x, y)
    or not ground.groundReady(x-radius, y-radius) or not ground.groundReady(x+radius, y-radius)
    or not ground.groundReady(x-radius, y+radius) or not ground.groundReady(x+radius, y+radius) then return false end
  return true
end

function M.update(anchorId, player, view, frameMs, fill, cover)
  local cliffSupport = nil
  if not next(tiles) then return end
  if frameMs and frameMs <= 0 then return end
  frameN = frameN + 1
  if frameN % M.EVERY_N ~= 0 then return end
  local limit, elapsed = frameMs or M.FRAME_MS, M.clock()
  if not setup() then return end
  if not dirty and not ghostSince and #foci == 0 and lastPass and lastPass.anchor == anchorId and player
      and math.abs(player.x - lastPass.x) + math.abs(player.y - lastPass.y) < M.RECHECK_M
      and (view and lastPass.vx and math.abs(view.x - lastPass.vx) + math.abs(view.y - lastPass.vy) < M.RECHECK_M
        or not view and not lastPass.vx)
      and lastPass.clock() < M.RECHECK_S * 1000 then
    M.skipped = (M.skipped or 0) + 1      -- (diagnostics)
    topUpPool(frameMs, cover, elapsed)
    return
  end
  dirty = false                           -- (set again below by anything this pass leaves undone)
  -- (the quick reject below assumes the car and the view moved less than its margin since the last pass, so no
  -- tile's distance crossed a boundary unseen; a bigger jump - a camera cut, a teleport the server has not
  -- resent the tiles of yet - scans every tile this pass)
  local prevPass = lastPass
  local rejectOK = true
  if prevPass and player then
    if math.abs(player.x - prevPass.x) + math.abs(player.y - prevPass.y) > 256 then rejectOK = false end
    if view and prevPass.vx and math.abs(view.x - prevPass.vx) + math.abs(view.y - prevPass.vy) > 256 then rejectOK = false end
  end
  lastPass = player and { anchor = anchorId, x = player.x, y = player.y, vx = view and view.x, vy = view and view.y,
    clock = stopwatch.new() } or nil
  local budget = M.PER_FRAME * M.EVERY_N
  -- the previous pass's work, for a hitch's context (core.perfContext: the engine's tick pays for a pass's Forest
  -- changes, 0.5 us an item of every shape touched; a repeatable 136-612 ms tick beside a Manhattan park, 2026-11-08)
  local w = frameWork[2]
  frameWork[2], frameWork[1] = frameWork[1], w
  local nTouched = 0
  for _ in pairs(touched) do nTouched = nTouched + 1 end
  w.made, w.removed, w.shapes, w.items, w.new, w.forests = M.made - workMade, M.removed - workRemoved, nTouched,
    touchedItems, newShapes, newForests
  workMade, workRemoved = M.made, M.removed
  newForests = 0
  M.lastShapeItems = touchedItems        -- the previous frame's (diagnostics)
  touched, touchedItems, newShapes = {}, 0, 0
  if fill == nil then fill = frameMs ~= nil and frameMs >= M.LOADING_FRAME_MS end
  newShapeCap = frameMs == nil and math.huge or (fill and M.NEW_SHAPES_FILL or M.NEW_SHAPES_PER_FRAME)
  releaseGhosts(anchorId, player)
  bandCapsUpdate()
  for li = #tileList, 1, -1 do               -- (backwards: a tile removed takes the last one's place, already seen)
    local key = tileList[li]
    local t = tiles[key]
    if (not t.geo and t.anchor ~= anchorId and not t.ghost) or t.drop or t.flush then
      local f = t.forestId and scenetree.findObjectById(t.forestId)
      local fd = f and f:getData()
      local left = false
      for i, it in pairs(t.made) do
        if budget <= 0 or elapsed() > limit then dirty = true; return end
        local sh = t.madeShape[i]
        if not sh or allow(sh) then
          if fd then removeItem(fd, it, sh) end
          t.made[i], t.solid[i], t.madeShape[i] = nil, nil, nil
          liveItems = liveItems - 1
          budget = budget - 1
        else left = true end
      end
      if not left and t.flush and not t.drop then
        -- (a moved geotile emptied: made again at its placement, the Forest back where it was made)
        if f then f:setPosRot(0, 0, 0, 0, 0, 0, 1) end
        t.flush, t.moved, t.madePl, t.madeYaw = nil, nil, t.pl, nil
        t.shown, t.band, t.near, t.pending, t.scan, t.farScan = 0, nil, nil, true, nil, nil
        M.geoFlushed = M.geoFlushed + 1
        dirty = true
      elseif not left then
        releaseForest(t)
        setTile(key, nil)
      else dirty = true end
    end
  end
  if not player then return end
  -- nearest tiles first (to the camera when it is away: view), and the distance to the car (the colliding items).
  -- Only the tiles with something to change are ordered: their keys, distances and targets in arrays kept from pass to
  -- pass, sorted as plain numbers (orderKey) by the default `<`. A table per tile, every tile sorted with a Lua
  -- comparator, cost ~4 ms a pass and 580 KB of garbage over the 5,500 tiles of a drive through LA (2026-11-02),
  -- outside the tree frame's time limit: every third frame ~10 ms, which the frame pacer spread over every frame.
  local function boxDist(p, t)
    local h = t.half or 128
    local dx = math.max(math.abs(p.x - t.cx) - h, 0)
    local dy = math.max(math.abs(p.y - t.cy) - h, 0)
    return math.sqrt(dx * dx + dy * dy)
  end
  -- behind the moving car (BEHIND_M above; the heading roads.lua keeps): no solid items
  local okR, roadsM = pcall(require, 'beamngEarth/roads')
  local bdir = okR and type(roadsM) == 'table' and roadsM.behindDir and roadsM.behindDir() or nil
  local function behind(t)
    if not bdir then return false end
    return roadsM.behindBy(player, bdir, t.cx, t.cy, t.half or 128) >= M.BEHIND_M + (t.near and M.BEHIND_HYST_M or 0)
  end
  -- solid round other players' cars too (collisionfoci.lua: the foci with trees; traffic has none)
  local function nearFocus(t)
    for _, f in ipairs(foci) do
      if f.trees and boxDist(f, t) <= M.SOLID_M + (t.near and M.SOLID_HYST_M or 0) then return true end
    end
    return false
  end
  local oKeys, oD, oSort = passOrder.keys, passOrder.d, passOrder.sort
  local oWant, oBand, oNear, oCapD = passOrder.want, passOrder.band, passOrder.near, passOrder.capd
  -- the street furniture's lead at speed (PROP_LEAD_S): its tiles ahead of the car measured that much nearer for the
  -- groups' caps (GROUP_MAX_M), so a door / hydrant / sign shows seconds ahead at any speed, not 120-200 m out
  local leadM, lhx, lhy = 0, 0, 0
  local psp = player.speed or 0
  local reachR = M.REACH and M.reachRadius(psp) or M.SOLID_M      -- (the car's radius for solid tiles / items)
  local reachStep = math.max(M.REACH_STEP_M, psp * M.REACH_STEP_S)
  -- (the boxes round solid items made, roads.requestCollision: within CLOSE_M; with REACH within roads.needReach too,
  -- which at speed is farther: an item made solid that late is due by the NEED rule, not the next rebuild)
  local boxR = math.max(M.CLOSE_M, okR and type(roadsM) == 'table' and roadsM.needReach and M.REACH
    and roadsM.needReach(psp) or 0)
  local boxR2 = boxR * boxR
  if M.PROP_LEAD_S > 0 and psp > M.PROP_LEAD_MIN_MS and psp < 150 then
    leadM = math.min(M.PROP_LEAD_MAX_M, psp * M.PROP_LEAD_S)
    lhx, lhy = (player.vx or 0) / psp, (player.vy or 0) / psp
  end
  -- the largest finite ring / cap boundary: beyond it a tile's want cannot change (the 1e9 ring's rank and the
  -- last TILE_CAP's thinning are constant there); the pass's quick reject below measures against this
  local ringMaxD = 0
  for _, r in ipairs(M.RINGS) do if r[1] < 1e8 and r[1] > ringMaxD then ringMaxD = r[1] end end
  for _, r in ipairs(M.TILE_CAP) do if r[1] < 1e8 and r[1] > ringMaxD then ringMaxD = r[1] end end
  local nOrder = 0
  for li = 1, #tileList do
    local key = tileList[li]
    local t = tiles[key]
    if (not t.geo and t.anchor ~= anchorId) or t.drop or t.flush then goto continue end     -- still being emptied
    -- (quick reject: a tile whose last completed row pass was already beyond every distance that can change
    -- its want / band / near - the rings' and TILE_CAP's boundaries, its groups' caps plus the furniture lead,
    -- the car's collision radius with its hysteresis, a focus's solid radius - holds the settled far targets in
    -- t.shown / t.band / t.near (t.farScan, set where the row pass completes), so if its distances from the car
    -- and the view are beyond them now as well, skipping it changes nothing. Tiles pending, moved or focus-solid
    -- are always visited, so a queued transition is finished before the tile can be skipped; a resent tile starts
    -- without the flag (addTile) and is scanned again. band itself sums the global caps out to 6,000 m, but no row
    -- decision reads it - rows read their own group's cap against capD, and beyond the radius capD is beyond
    -- every cap of the tile's groups. The pass then scans a drive's ~5,500 tiles only out to that radius, not
    -- all of them, every EVERY_N-th frame)
    if rejectOK and t.farScan and not t.moved and not t.pending and not t.byFocus then
      local h = t.half or 128
      local ax = math.abs(player.x - t.cx) - h
      if ax < 0 then ax = 0 end
      local ay = math.abs(player.y - t.cy) - h
      if ay < 0 then ay = 0 end
      local car2 = ax * ax + ay * ay
      local R = ringMaxD
      local mc = t.maxCap or 0
      if mc > R then R = mc end
      if t.furn then R = R + M.PROP_LEAD_MAX_M end
      R = R + 512                    -- (past the last boundary by two tile widths: a crossing is caught on the way)
      local R2 = R * R
      if car2 > R2 then
        local skip = not view
        if view then
          local vx = math.abs(view.x - t.cx) - h
          if vx < 0 then vx = 0 end
          local vy = math.abs(view.y - t.cy) - h
          if vy < 0 then vy = 0 end
          skip = vx * vx + vy * vy > R2
        end
        -- (the car's effective collision radius at the current speed - reachRadius with REACH on - plus its
        -- hysteresis: near can still reach out that far, and the tile's solid items change with it)
        if skip and (car2 <= reachR * reachR or (t.near and car2 <= (reachR + M.SOLID_HYST_M) ^ 2)) then skip = false end
        if skip and #foci > 0 then
          local fr = M.SOLID_M + (t.near and M.SOLID_HYST_M or 0)
          local fr2 = fr * fr
          for _, f in ipairs(foci) do
            if f.trees then
              local fx = math.abs(f.x - t.cx) - h
              if fx < 0 then fx = 0 end
              local fy = math.abs(f.y - t.cy) - h
              if fy < 0 then fy = 0 end
              if fx * fx + fy * fy <= fr2 then skip = false; break end
            end
          end
        end
        if skip then
          M.scanSkipped = (M.scanSkipped or 0) + 1      -- (diagnostics)
          goto continue
        end
      end
    end
    do
      local dCar = boxDist(player, t)
      local dist = view and math.min(boxDist(view, t), dCar) or dCar
      local want = tileThreshold(dist, t)
      local capD = dist
      if leadM > 0 and t.furn and (t.cx - player.x) * lhx + (t.cy - player.y) * lhy > -(t.half or 128) then
        capD = math.max(0, dist - leadM)
      end
      local band = groupBand(t, capD)
      local nearD = dCar <= reachR or (t.near and dCar <= reachR + M.SOLID_HYST_M)
      local isBehind = nearD and behind(t)
      -- (a tile within SOLID_M kept from solid only by BEHIND: its items made solid again are all sent with a box,
      -- however far, until it leaves SOLID_M: the car turned back to it)
      if isBehind then t.restore = true elseif not nearD then t.restore = nil end
      local mine = nearD and not isBehind
      local focusNear = nearFocus(t)
      local near = mine or focusNear or false
      t.byFocus = (near and not mine) or nil      -- (solid for another player's car only: every item sent with a box)
      -- REACH: the car's own near tiles pick their solid items by distance (t.reach: the car, the radius and the
      -- heading their last pass used); every item of a tile near another player's car stays solid
      local reach = M.REACH and mine and not focusNear or false
      if reach ~= (t.reach ~= nil) then
        t.reach = reach and {} or nil
        if near == t.near then t.pending = true end
      elseif reach and not t.pending then
        local k = t.reach
        local moved = k.x and (math.abs(player.x - k.x) + math.abs(player.y - k.y)) or math.huge
        local dirChanged = (bdir == nil) ~= (k.dx == nil)
          or (bdir and (bdir.x * k.dx + bdir.y * k.dy) < M.REACH_DIR_COS)
        if moved >= reachStep or math.abs(reachR - (k.r or 0)) >= reachStep or dirChanged then
          -- (a tile wholly within the radius, the heading unset then and now, has every item solid already)
          local far = math.sqrt((math.abs(player.x - t.cx) + (t.half or 128)) ^ 2
            + (math.abs(player.y - t.cy) + (t.half or 128)) ^ 2)
          if bdir or k.dx or not k.all or far > reachR then t.pending = true end
        end
      end
      if t.moved or want ~= t.shown or band ~= t.band or near ~= t.near or t.pending then
        nOrder = nOrder + 1
        oKeys[nOrder], oD[nOrder] = key, dist
        oWant[nOrder], oBand[nOrder], oNear[nOrder], oCapD[nOrder] = want, band, near, capD
        local priority = dist
        if not view and t.furn and psp >= 25 and leadM > 0 then
          local dx, dy = t.cx - player.x, t.cy - player.y
          local side = math.abs(dx * lhy - dy * lhx)
          if dx * lhx + dy * lhy >= 0 and side <= (t.half or 128) then
            priority = math.max(0, dist - leadM)
          end
        end
        oSort[nOrder] = M.orderKey(priority, nOrder)
      end
    end
    ::continue::
  end
  for i = nOrder + 1, passOrder.n do
    oKeys[i], oD[i], oSort[i], oWant[i], oBand[i], oNear[i], oCapD[i] = nil, nil, nil, nil, nil, nil, nil
  end
  passOrder.n = nOrder
  table.sort(oSort)
  -- a tile near the car with work left (its rows not all made): the pass's time limit raised to NEAR_URGENT_MS (0: off)
  if M.NEAR_URGENT_MS > 0 and nOrder > 0 and oD[oSort[1] % ORDER_SLOTS] <= M.NEAR_URGENT_M then
    limit = math.max(limit, M.NEAR_URGENT_MS)
  end
  local nearMade, nearBare = false, false   -- (solid items made; ... some with no box or late point: the next rebuild)
  local madeBoxes, cb = nil, nil            -- (boxes { x0, y0, x1, y1 } round the solid items made, one a tile)
  local lateMade = nil                      -- (... and the REACH items made solid farther out: { x1, y1, ... }, roads.requestLate)
  local rowsScanned = 0
  local function finish()
    M.lastRows = rowsScanned                -- (diagnostics; rowsTotal: every pass's so far)
    M.rowsTotal = M.rowsTotal + rowsScanned
    if nearMade then
      local ok, roads = pcall(require, 'beamngEarth/roads')
      if ok and roads.requestCollision then
        -- (REACH: every item made solid has a box or a late point, each due by its own distance; no bare request,
        -- which would start the RELOAD_EVERY_S timer for them as well)
        if nearBare or not roads.requestLate then roads.requestCollision() end
        for _, b in ipairs(madeBoxes or {}) do roads.requestCollision({ b[1], b[2], 0, b[3], b[4], 0 }) end
        if lateMade and roads.requestLate then roads.requestLate(lateMade) end
      end
      nearMade, nearBare, madeBoxes, cb, lateMade = false, false, nil, nil, nil
    end
  end
  -- a pass over a tile's rows stopped (its frame's time or items, or no Forest yet): the next pass for the same targets
  -- goes on from row i, or from the first row it left for another frame (skipped: its shapes were full), not from
  -- the tile's first row (a dense tile's 6000 rows looked at again in every frame of its pass)
  local function stop(t, i, skipped, want, band, near)
    t.pending = true
    dirty = true
    t.scan = { from = math.min(i, skipped or i), want = want, band = band, near = near }
    finish()
  end
  local t, fd = nil, nil                    -- the tile looked at, and its Forest data (made when it first needs an item)
  local function data()                     -- (one closure for the pass, not one a tile)
    if not fd then
      local fo = forest(t)
      fd = fo and fo:getData()
    end
    return fd
  end
  for oi = 1, nOrder do
    local at = oSort[oi] % ORDER_SLOTS
    local dist = oD[at]
    local want, band, near = oWant[at], oBand[at], oNear[at]
    local capDist = oCapD[at] or dist
    t, fd, cb = tiles[oKeys[at]], nil, nil
    if t.moved then
      -- a moved geotile: its items made again at its placement (the first loop, next pass). Near, it must collide;
      -- far, the engine draws its items' distant impostors without the Forest's transform: a rebase's 767 m shift
      -- left whole tiles of rocks and shrubs floating over the valley as specks (the user, 2026-11-01)
      t.flush = true
      dirty = true
      goto nexttile
    end
    if want ~= t.shown or band ~= t.band or near ~= t.near or t.pending then
      if rowsScanned > M.ROWS_PER_FRAME then dirty = true; finish(); return end   -- (its pass in a later frame: pending kept)
      t.pending = false
      local scan = t.scan
      local from = scan and scan.want == want and scan.band == band and scan.near == near and scan.from or 1
      t.scan = nil
      local f, s, names = t.f, t.s, t.groups or GROUPS
      -- REACH: an item of the car's own near tile is solid within reachR of it (REACH_HYST_M more once solid), not
      -- behind it; rOn2 nil: every item of a near tile (another player's car, or REACH off)
      local rOn2, rOff2, behindOn, behindOff, rpl = nil, nil, nil, nil, nil
      if near and t.reach then
        rOn2, rOff2 = reachR * reachR, (reachR + math.max(M.REACH_HYST_M, reachStep)) ^ 2
        behindOn, behindOff = -M.BEHIND_M, -(M.BEHIND_M + M.BEHIND_HYST_M)
        rpl = t.geo and (t.madePl or t.pl) or nil
      end
      rowsScanned = rowsScanned + math.max(0, t.n - from + 1)
      local skipped = nil
      for i = from, t.n do
        if (i - from) % CHECK_ROWS == CHECK_ROWS - 1 and elapsed() > limit then
          stop(t, i, skipped, want, band, near); return
        end
        local b = (i - 1) * s
        local r = f[b + F_RANK]
        local g = names[f[b + F_GROUP] + 1]
        local cap = g and (M.capsNow[g] or ((clifftalus.enabled and clifftalus.isGroup(g)) and clifftalus.MAX_DISTANCE_M))
        local isGuardrail = M.isBarrier(g)
        if isGuardrail then
          -- Preserve continuous 3 m runs until a tile cap actually requires thinning.
          local rowCap
          for _, limit in ipairs(M.TILE_CAP) do
            if dist <= limit[1] then rowCap = limit[2]; break end
          end
          if cap and capDist > cap then
            r = 2
          elseif not rowCap or t.n <= rowCap then
            r = 0
          end
        elseif cap and capDist > cap then
          r = 2     -- this group is not shown this far out
        end
        -- the far clumps beyond CLUMP_M, the trees they stand for within it
        if g and M.FAR_ONLY[g] then
          if dist <= M.CLUMP_M then r = 2 end
        elseif f[b + F_SCALE] < 0 and dist > M.CLUMP_M then
          r = 2
        end
        if g and M.groupOff[g] then r = 2 end    -- a group the player turned off (setGroupEnabled)
        -- a group this mod has no shapes for (a newer server's): left out, not drawn as a tree
        if g and not M.CATALOG[g] and not (clifftalus.enabled and clifftalus.isGroup(g)) then
          r = 2
          if not M.unknownGroups[g] then M.unknownGroups[g] = true; log('W', 'beamngEarth.trees', 'no shapes for group ' .. g) end
        end
        -- an item something else stands in for (navgraph.lua's switchable signal heads), or one in the way of
        -- something (townsigns.lua: a tree in front of a town sign); no call at all when nothing hides (every row)
        if g and (M.suppress or next(M.hiders)) and hidden(g, f[b + F_X], f[b + F_Y], t.anchor, t, f[b + F_Z]) then r = 2 end
        if (clifftalus.enabled and clifftalus.isGroup(g)) then
          if not clifftalus.available(g) or M.groupOff.cliff_rock then r = 2 end
          if r < want and not t.made[i] then
            cliffSupport = cliffSupport or {}
            if not M.cliffGroundReady(t, i, cliffSupport) then
              skipped = skipped or i
              r = 2
            end
          end
          if r < want and not M.CATALOG[g] then
            -- One private material/model preparation step, under the existing
            -- loading budget. Model import still uses the usual Forest budget.
            local ok, catalog = pcall(clifftalus.catalog, g, true)
            if ok and catalog then
              M.CATALOG[g] = catalog
              M.GROUP_MAX_M[g] = clifftalus.MAX_DISTANCE_M
            elseif not ok then
              clifftalus.fail(g, catalog)
            end
            stop(t, i, skipped, want, band, near); return
          end
        end
        local solid = near and not M.NO_COLLIDE[g or '']
        if solid and rOn2 and r < want then
          local x, y = f[b + F_X], f[b + F_Y]
          if rpl then x, y = geotile.apply(rpl, x, y, f[b + F_Z]) end
          local dx, dy = x - player.x, y - player.y
          local was = t.solid[i] == true
          solid = dx * dx + dy * dy <= (was and rOff2 or rOn2)
          if solid and bdir and M.REACH_BEHIND and dx * bdir.x + dy * bdir.y < (was and behindOff or behindOn) then
            solid = false
          end
        end
        if r < want and (not t.made[i] or (t.solid[i] == true) ~= solid) then
          local sh, sc = shapeOf(t, i)
          if budget <= 0 then stop(t, i, skipped, want, band, near); return end
          if allow(sh) then
            local d = data()
            if not d then stop(t, i, skipped, want, band, near); return end      -- (a new Forest: next frame)
            if t.made[i] then removeItem(d, t.made[i], t.madeShape[i]); budget = budget - 1; liveItems = liveItems - 1 end  -- solid <-> not
            t.made[i] = makeItem(d, t, i, sh, sc, solid, g, t.variant)
            if t.made[i] then liveItems = liveItems + 1 end
            t.solid[i] = (t.made[i] and solid) or nil      -- true or nil
            t.madeShape[i] = t.made[i] and sh or nil
            if solid then
              nearMade = true
              local x, y = itemPos and itemPos.x, itemPos and itemPos.y   -- (where makeItem put it)
              if t.made[i] and x and (t.restore or t.byFocus
                  or (x - player.x) ^ 2 + (y - player.y) ^ 2 <= boxR2) then
                if not cb then
                  cb = { x, y, x, y }
                  madeBoxes = madeBoxes or {}
                  madeBoxes[#madeBoxes + 1] = cb
                else
                  if x < cb[1] then cb[1] = x end
                  if y < cb[2] then cb[2] = y end
                  if x > cb[3] then cb[3] = x end
                  if y > cb[4] then cb[4] = y end
                end
              elseif t.made[i] and x and t.reach then
                -- (REACH: due once the car is within roads.hardReach of it, if no rebuild came before: a rebuild
                -- without a deadline may wait ROLL_DEFER_S while the car rolls, longer than the 200 m take)
                lateMade = lateMade or {}
                lateMade[#lateMade + 1] = x
                lateMade[#lateMade + 1] = y
              else nearBare = true end
            end
            budget = budget - 1
            if elapsed() > limit then stop(t, i + 1, skipped, want, band, near); return end
          else skipped = skipped or i end          -- another frame (this one's shapes are full)
        elseif r >= want and t.made[i] then
          if budget <= 0 then stop(t, i, skipped, want, band, near); return end
          if allow(t.madeShape[i] or '') then
            local d = data()
            if not d then stop(t, i, skipped, want, band, near); return end
            removeItem(d, t.made[i], t.madeShape[i])
            t.made[i], t.solid[i], t.madeShape[i] = nil, nil, nil
            liveItems = liveItems - 1
            budget = budget - 1
            if elapsed() > limit then stop(t, i + 1, skipped, want, band, near); return end
          else skipped = skipped or i end
        end
      end
      t.shown = want
      if t.reach then         -- (REACH: what this pass measured from; all: every item within the radius, no heading)
        local far = math.sqrt((math.abs(player.x - t.cx) + (t.half or 128)) ^ 2
          + (math.abs(player.y - t.cy) + (t.half or 128)) ^ 2)
        t.reach = { x = player.x, y = player.y, r = reachR, dx = bdir and bdir.x, dy = bdir and bdir.y,
          all = not bdir and far <= reachR }
      end
      t.band = band
      t.near = near
      -- (the quick reject's flag: this row pass completed at these targets; farScan marks that it completed
      -- beyond every boundary (want is constant there), so the tile's shown / band / near are its settled far
      -- targets - the reject tests the tile's current distances against the same radius)
      local R = ringMaxD
      local mc = t.maxCap or 0
      if mc > R then R = mc end
      if t.furn then R = R + M.PROP_LEAD_MAX_M end
      t.farScan = (dist > R + 512) and not near or nil
      if skipped then t.pending = true; t.scan = { from = skipped, want = want, band = band, near = near }; dirty = true end
    end
    ::nexttile::
  end
  finish()
  -- the loading cover: the other tiles' shapes loaded now (warmShapes); a pass left with work keeps the passes going
  if fill and frameMs and M.WARM_PER_PASS > 0 and not warmShapes(player, limit, elapsed) then dirty = true end
  if frameMs and everN ~= savedN then M.saveShapes(false) end
  if (budget == M.PER_FRAME * M.EVERY_N or M.POOL_SPARE_DRIVE > 0 and newShapes == 0) and newForests == 0 then
    topUpPool(frameMs, cover, elapsed)
  end
end
-- New tree shapes and Forests of the current pass (core.lua: a slow frame's context in the anonymous summary, when the
-- pass changed items: M.made / M.removed)
function M.passNew() return newShapes + newForests end

-- Disconnect, a new server session, mod unload: every item removed.
function M.clear()
  for _, t in pairs(tiles) do
    local f = t.forestId and scenetree.findObjectById(t.forestId)
    local fd = f and f:getData()
    for i, it in pairs(t.made) do if fd then removeItem(fd, it, t.madeShape[i]) end end
    releaseForest(t)
  end
  tiles, tileList, tileAt, frameN, dirty, lastPass = {}, {}, {}, 0, true, nil
  liveItems = 0
end

-- Level end: the level deletes its objects itself.
function M.reset()
  tiles, tileList, tileAt, types, ready, pool, forestCount, pop = {}, {}, {}, {}, false, {}, 0, {}
  basePop, warmForestId = {}, nil
  everMade, everN, savedN = {}, 0, 0
  dirty, lastPass = true, nil
  liveItems = 0
end

-- Every tile's items counted (the old status loop; the tests check the running count against it).
function M.countItems()
  local items = 0
  for _, t in pairs(tiles) do for _ in pairs(t.made) do items = items + 1 end end
  return items
end

-- keepup.lua (a debug recorder): the rows within r of (px, py) a tree pass should show there now and are not made
-- ({ key, i, group, x, y, reason }; reason: 'flush' a moved geotile being made again, 'pending' its pass not done,
-- '' otherwise). The pass's own rules for a row (M.update), the car's distance for the tile's (no camera).
function M.keepupMissing(px, py, r)
  local out = {}
  for li = 1, #tileList do
    local key = tileList[li]
    local t = tiles[key]
    local h = t.half or 128
    local bx = math.max(math.abs(px - t.cx) - h, 0)
    local by = math.max(math.abs(py - t.cy) - h, 0)
    local dist = math.sqrt(bx * bx + by * by)
    if dist <= r and not t.drop and (t.geo or not t.ghost) then
      local want = tileThreshold(dist, t)
      local f, s, names = t.f, t.s, t.groups or GROUPS
      local pl = t.geo and t.pl
      local lx, ly, ax, ay = px, py, 1, 0
      if pl then                      -- (the car in the tile's frame, for a quick test of each row)
        local ox, oy = geotile.apply(pl, 0, 0, pl.pz)
        local ex, ey = geotile.apply(pl, 1, 0, pl.pz)
        ax, ay = ex - ox, ey - oy
        lx = (px - ox) * ax + (py - oy) * ay
        ly = -(px - ox) * ay + (py - oy) * ax
      end
      local r2 = (r + 5) * (r + 5)
      for i = 1, t.n do
        local b = (i - 1) * s
        local x, y = f[b + F_X], f[b + F_Y]
        if (x - lx) * (x - lx) + (y - ly) * (y - ly) <= r2 and not t.made[i] then
          local g = names[f[b + F_GROUP] + 1]
          local rk = f[b + F_RANK]
          local cap = g and (M.capsNow[g] or ((clifftalus.enabled and clifftalus.isGroup(g)) and clifftalus.MAX_DISTANCE_M))
          if M.isBarrier(g) then
            local rowCap
            for _, lim in ipairs(M.TILE_CAP) do if dist <= lim[1] then rowCap = lim[2]; break end end
            if cap and dist > cap then rk = 2 elseif not rowCap or t.n <= rowCap then rk = 0 end
          elseif cap and dist > cap then rk = 2 end
          if g and M.FAR_ONLY[g] then
            if dist <= M.CLUMP_M then rk = 2 end
          elseif f[b + F_SCALE] < 0 and dist > M.CLUMP_M then rk = 2 end
          if g and (M.groupOff[g] or not M.CATALOG[g]) then rk = 2 end
          if rk < want and g and (M.suppress or next(M.hiders)) and hidden(g, x, y, t.anchor, t, f[b + F_Z]) then rk = 2 end
          if rk < want then
            local wx, wy = x, y
            if pl then wx, wy = geotile.apply(pl, x, y, f[b + F_Z]) end
            local ddx, ddy = wx - px, wy - py
            if ddx * ddx + ddy * ddy <= r * r then
              out[#out + 1] = { key = key, i = i, group = g or '?', x = wx, y = wy,
                reason = t.flush and 'flush' or (t.moved and 'moved') or (t.pending and 'pending') or '' }
            end
          end
        end
      end
    end
  end
  return out
end

-- Diagnostics (probes, tools): the solid items made now, by group, and the tiles with work left. Walks every tile.
function M.solidStats()
  local solid, byGroup, pending = 0, {}, 0
  for li = 1, #tileList do
    local t = tiles[tileList[li]]
    if t.pending then pending = pending + 1 end
    local names = t.groups or GROUPS
    for i in pairs(t.solid) do
      solid = solid + 1
      local g = names[t.f[(i - 1) * t.s + F_GROUP] + 1] or '?'
      byGroup[g] = (byGroup[g] or 0) + 1
    end
  end
  return { solid = solid, byGroup = byGroup, pending = pending, live = liveItems, tiles = #tileList }
end

-- Diagnostics: the items made within r of (px, py), where they were made: { x, y, z, solid, group }.
function M.itemsNear(px, py, r)
  local out = {}
  for li = 1, #tileList do
    local t = tiles[tileList[li]]
    local h = t.half or 128
    if math.abs(px - t.cx) <= r + h and math.abs(py - t.cy) <= r + h then
      local names, pl = t.groups or GROUPS, t.geo and (t.madePl or t.pl) or nil
      for i in pairs(t.made) do
        local b = (i - 1) * t.s
        local x, y, z = t.f[b + F_X], t.f[b + F_Y], t.f[b + F_Z]
        if pl then x, y, z = geotile.apply(pl, x, y, z) end
        if (x - px) ^ 2 + (y - py) ^ 2 <= r * r then
          out[#out + 1] = { x = x, y = y, z = z, solid = t.solid[i] == true, group = names[t.f[b + F_GROUP] + 1] or '?' }
        end
      end
    end
  end
  return out
end

function M.status()
  local n, items, pending = #tileList, 0, 0
  for li = 1, n do                       -- (a numeric loop: compiled; pairs runs in the interpreter)
    local t = tiles[tileList[li]]
    if t.pending or t.shown == 0 then pending = pending + 1 end
  end
  if M.COUNT_ITEMS then items = liveItems else items = M.countItems() end
  return { tiles = n, items = items, pending = pending, made = M.made, removed = M.removed, errors = M.errors,
    geoMoved = M.geoMoved, geoFlushed = M.geoFlushed }   -- (geotiles: placed again at a rebase, made again)
end

return M
