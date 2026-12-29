-- Far field (protocol 4, docs/V1_3_SPEC.md B-E over docs/V1_2_DESIGN.md 2.3, 2.5, 2.7, 5.4, 6, 12):
-- render-only TSStatic tiles from server-written .cdae (or .dae) files, kept as a dynamic-LOD
-- quadtree by the server.
--
-- Messages (core.lua routes them here):
--   far_tile {anchorId, key, level, shape, pos = SW corner, err, sink?, state = 'group'|'prefetch',
--             material?, texture?, detail?, tex?}
--     A tile to load. It is created HIDDEN (probe P6: a hidden TSStatic pays its whole import at
--     registerObject, and unhiding later costs nothing), within the governor's budget. 'prefetch'
--     tiles load only when nothing else waits.
--     With `material` (protocol 4, satellite imagery) the tile's own Material (mapTo = material,
--     colorMap = texture, detail map on UV1 if `detail`) is created first, as its own governor unit,
--     and deleted with the last tile using it (satmat.lua). Without it (protocol 3 tiles,
--     `--imagery off`) the tile uses the static far-tile material. `tex` (FORMAT 4, docs/V1_4_SPEC.md
--     3.1 M1) is the texture's edge in px: the governor unit kind cdaeTex128/256/512 (governor.texKind).
--   far_swap {anchorId, id, add = [keys], remove = [keys], dIn?, dOut?}
--     One LOD change. It runs once every add is loaded, never earlier ("no removal before the
--     replacement is loaded", so never a hole), and groups that share a key run in arrival order.
--     It runs as an instant swap (C1): the removed tiles hide in the frame the added ones show, so
--     two LODs of the same ground are never drawn together (crossover.CROSS = 0, 2026-11-21). With
--     CROSS = 1 it runs as a C2 vertical crossover (crossover.lua) whenever any of it is in view, at
--     any distance (v1.3 D), and at the transition cap a group in view within NEAR_POP_M waits for
--     a free slot instead of popping.
--     dIn >= max(new - old), dOut >= max(old - new) are the server's measured amplitudes; without
--     them (or for a one-sided group) the bound 1.2 * (err_new + err_old) + 0.2 m is used.
--   far_remove {anchorId, key}  a prefetch eviction, or a previous anchor's tile after a rebase:
--     applied once every tile received before it is shown (v1.1 rule).
--   far_done {anchorId, count}  the desired set is sent; after a rebase, the previous anchor's tiles
--     go once everything received is shown.
--   far_retex {anchorId, key, texture}  (--colormatch / --deshadow) the server rendered the texture of a
--     tile this module shows or holds again, under a new file name: the tile's material switches to it
--     (satmat requestRetex / retexNext: colorMap + flush + reload) as a governor unit 'retex', at most
--     RETEX_PER_FRAME per frame. A key that is neither shown nor loading under the current anchor (gone
--     meanwhile, or a previous anchor's) is ignored; a tile whose material is not created yet just
--     takes the new file when it is. Nothing is deleted here: the server deletes the old file with the
--     tile's other files.
-- Keys are opaque. A tile's footprint is [pos.x, pos.x + 256*2^level] x [pos.y, ...] (levels below
-- 0 are the finer near tiles of mesh mode: L-1 = 128 m, L-2 = 64 m), or the AABB of its `poly` (flat x, y list).
--
-- Global far tiles (geotiles phase 3b, hello.globalFar = GLOBAL_FAR; server farfield.select_global): from far level 3
-- up the server sends tiles of the Web-Mercator grid (key 'm<z>_<x>_<y>') made in their own frame: far_tile.frame
-- {lat, lon}, pos {0, 0, pivot z}, poly (its quad in the anchor's world, for the footprint). This module places them
-- into the current anchor's world (geotile.placement at the pivot: rigid, setPosRot) and keeps them across rebases and
-- teleports, placed again into the new anchor (transform / switchAnchor with the new anchor): the server keeps them
-- shown and never sends them again. Their instances carry anchor GLOBAL_AID (0). Near the player the anchor's own
-- tiles fill the refined global tiles; those across that region's edge are pieces ('<L>_<i>_<j>_c<z>_<x>_<y>', a
-- node's mesh cut to a global tile, footprint from poly).
--
-- Near visual (server hello.nearVisual, setNearVisual):
--   'terrain' (v1.2): the TerrainBlock is the visible near ground. The server keeps the 8 x 8 L0
--     tiles under the committed block loaded, and this module decides their state locally from the
--     block's [cx-1024, cx+1024]^2 ("covered", design 2.3; coverOf):
--       N/E edge ring (touching the block's N or E boundary): the under-floor of the 1-2 m N/E strip past the
--         block's collidable width (lattice.lua), its top sunk under the block's floor (the terrain message's zBase)
--         and at least by the server's `sink`, so no part of it reaches the block's surface;
--       every other covered tile: hidden (2026-11-21: the server's `sink` is measured against the tile's own lattice,
--         and a sunk edge tile stood through a provisional or re-graded block's road cuts);
--       across the block's edge ('partial', a hard commit's coarse tile): sunk by the server's exact cover sink
--         against this block (terrain message `cover`), else by its error bound.
--     onBlockCommit runs in the commit frame (the governor's heavy slot): newly uncovered tiles come
--     back at their true height at once; newly covered ones drop to their cover state at once too
--     (crossover.COVER_SINK_S = 0; with a positive value they sink over it, then hide if interior).
--   'detail' (2026-10-12): the mesh layout ('mesh' below) with the TerrainBlock drawn as the near ground
--     (aerial photo base colour, terrain.lua): tiles under it are covered as in 'terrain' mode, against
--     the 512² block (the server forces L-1 under it, so tile edges meet its 128 m-grid edges). The dev
--     tools' raw view (setRawView) shows the tiles instead, as in 'mesh' mode, without a server round trip.
--   'mesh' (v1.3 B): the TerrainBlock is physics-only (render disabled, core.lua/terrain.lua) and the
--     tiles are the whole visible ground: nothing is ever covered, sunk or hidden for the block, and
--     terrain-follow commits are not gated on far tiles (uncoverReady is always true). Queued tiles
--     import nearest the camera first, and after a rebase a previous anchor's tile goes as soon as
--     settled current tiles cover it (peekImport, dropCoveredOld).
--
-- After an origin rebase every tile is moved into the new frame (R*T + t, exact doubles kept here,
-- never read back from float32 scene positions) and kept while the server swaps it out. If a
-- previous anchor's add was dropped (still loading at the switch, or arriving late), the far_removes
-- of that anchor are ignored instead (the dropped tile may be what covered their area) and its
-- tiles wait for far_done.
--
-- Ground under the player (docs/V1_4_SPEC.md 3.0 M0, the `exactMiss` metric of 3.4): every update
-- given the player's position finds the shown tile under it by key lookup (no loop over tiles) and
-- counts the frame as an exact miss when, in mesh mode, that tile is not the exact level (the
-- physics lattice: L-2 with 32-cell tiles; M1's 64 cells make it L-1: core.lua sets it from
-- hello.cells through setExactLevel(exactLevelFor(cells))), is in a
-- crossover more than 1 cm off its height, or there is none. A previous anchor's exact tile counts
-- as exact. stats() reports exactMiss / exactFrames / underLevel; exactState() is for the per-frame
-- driver (tools/drive_driver.lua).
--
-- Server sessions (docs/ROADMAP.md "Robustness" 3): a restarted server numbers its anchors from 1
-- again and writes into a new session folder. Every instance remembers its session (switchAnchor's
-- `session`, the server's hello.sessionId), previous anchors' tiles are keyed by session and anchor,
-- so an old session's anchor 1 never meets the new one's, and heldAnchors() names only the current
-- session's anchors. heldSessions() lists the session folders whose files objects here still use
-- (shapes, and textures of the imagery materials): sent in hello and every pose, the server keeps
-- those folders until they are released.
--
-- Dev tools (dev.lua, docs/DEVTOOLS.md): setWatcher(w) makes this module call w.onAdd(inst) when a
-- tile's object is created, w.onRemove(id) when an object is deleted and w.onReset() when every
-- footprint moved (rebase) or the field was forgotten; eachTile / queuedTiles / counters are
-- read-only views; setFrozen(true) holds swap groups (inspection). Off by default: no watcher, not
-- frozen, so none of this does anything.

local M = {}

local geodesy = require('beamngEarth/geodesy')
local crossover = require('beamngEarth/crossover')
local lattice = require('beamngEarth/lattice')
local satmat = require('beamngEarth/satmat')
local governor = require('beamngEarth/governor')
local geotile = require('beamngEarth/geotile')

local floor, min, max, abs, huge, ln = math.floor, math.min, math.max, math.abs, math.huge, math.log
local sqrt, deg, rad, atan, tan = math.sqrt, math.deg, math.rad, math.atan, math.tan

M.MATERIAL = 'bngEarthFar_v3' -- the material name inside the server's shapes (design 6.2)
M.MATERIALS_FILE = '/levels/beamng_earth/art/shapes/beamngEarth/main.materials.json'
M.HIDE_DEPTH = 2.0      -- covered tile without a server `sink`: how far it sinks before it hides
M.DELETE_PRESSURE = 64  -- deletes wait for the import queue unless this many objects are doomed
-- Lazy unloading (the user, 2026-10-12: "maybe a more lazy unloading system would be better"): a tile
-- removed from the current anchor is kept hidden as a spare for SPARE_S, at most SPARE_MAX of them, and
-- revived when the server sends the same tile (key and shape file) again instead of importing it again.
-- An out-and-back flight imported 3-4x as many tiles per second on the way back as on the way out (the
-- server answered from its cache; the import is the mod's cost), at ~13 fps less. 0: delete at once.
M.VIEW_PENALTY = 3      -- import order: outside the camera's view cone a tile counts this many times as far
M.VIEW_MARGIN_DEG = 15  -- the cone: half the horizontal field of view plus this ...
M.VIEW_MAX_DEG = 80     -- ... at most this far off the camera's heading
M.SCREEN_ORDER = true   -- import order by size on screen (distance / edge), not distance (peekImport; false: the old),
                        -- where the block is the near ground ('terrain' / 'detail')
M.COVERED_PENALTY = 4   -- ... a tile under the shown block counts this many times as far
M.SPARE_MAX = 400
M.SPARE_S = 120
M.MAX_DT = 0.1          -- s; longest step of the transition clock per frame
M.EXACT_LEVEL = -2      -- the exact (physics lattice) level of the 32-cell mesh layout (server MESH_MIN_LEVEL)
M.MAX_LEVEL = 9         -- coarsest level (server farfield.MAX_LEVEL); the horizon mode's L10 tiles (M1h)
                        -- are never under the player (they split within 328 km), so shownAt stops here
M.EXACT_OFF = 0.01      -- m; an exact tile further than this off its height (crossover) is a miss
M.RETEX_PER_FRAME = 2   -- far_retex material switches per frame at most (each also a governor unit)
M.GLOBAL_FAR = 1        -- hello.globalFar: global far tiles placed here (server farfield.GLOBAL_PROTO)
M.GLOBAL_AID = 0        -- the anchor id of a global tile's instance (it belongs to none)

local pending = {}      -- key -> instance received but not shown yet (current anchor)
local nPendMain = 0     -- the main (not prefetch) instances in `pending`: kept at every write of `pending` (pendSet,
                        -- switchAnchor's recount, forget) and of a pending instance's `prefetch` (onSwap), so the
                        -- sweep's gate does not walk `pending` a frame (tq387 C9)
-- A pending tile's fence: a far_remove received after it waits for it (its seq; a re-sent copy keeps the first copy's,
-- onTile). pendMin: the least fence of the main tiles in `pending` (huge: none), nil = to walk (minPendingSeq): kept
-- at every write of `pending` and of a pending `prefetch`, so a far_remove waiting behind a tile walks nothing a frame.
local pendMin = nil
-- Every write of `pending[key]` goes through here (the counter, the memo).
local function pendSet(key, inst)
  local prev = pending[key]
  if prev and not prev.prefetch then
    nPendMain = nPendMain - 1
    if pendMin and (prev.fenceSeq or prev.seq) == pendMin then pendMin = nil end
  end
  pending[key] = inst
  if inst and not inst.prefetch then
    nPendMain = nPendMain + 1
    if pendMin then pendMin = min(pendMin, inst.fenceSeq or inst.seq) end
  end
end
local live = {}         -- key -> shown instance (current anchor), covered or not
function M.debugLive() return live end      -- (tests: .claude/devtools/floattrees.py, the ground under the trees)
local old = {}          -- 'anchorId/key' -> shown instance of a previous anchor
local oldCount = 0
local mainQ, mH, mT = {}, 1, 0 -- instances to import, FIFO (server order)
local preQ, pH, pT = {}, 1, 0  -- prefetch instances to import when mainQ is empty
local nQueued = 0       -- instances still to import
local groups = {}       -- far_swap groups in arrival order: { id, add, remove, state = 'wait'|'run'|'done', ... }
local activeGroups = 0  -- running crossovers
-- far_remove records { inst, seq, oldKey }, FIFO [rH, rT]. The tail is kept explicitly: once the
-- head entries are set to nil, #removals may return 0 (a border before them), not the tail.
local removals, rH, rT = {}, 1, 0
local doomed = {}       -- object ids to delete
local matOf = {}        -- doomed object id -> name of the per-tile material it holds (released at delete)
local doomedAnchor = {} -- doomed object id -> anchorId of its shape file (heldAnchors)
local doomedSession = {} -- doomed object id -> session of its instance (heldAnchors) ...
local doomedFolder = {}  -- ... and the session folder of its shape file (heldSessions)
-- Pooled shape files (server/matslots.py, 2026-10-16): the engine's frame cost grows with every distinct shape
-- file it ever loaded, so the server sends a fixed set of paths (<session>/slot_<n>.cdae) and puts each new tile's
-- shape there. A path must not be loaded while another object still holds it (the engine's cached shape would
-- be shared, or the file watcher would turn that object into the new tile): a spare or a doomed object holding
-- it is deleted first.
-- The server re-uses a slot once the mod reports the object (or never-spawned instance) of its latest far_tile with
-- it gone: far_tile.slotSerial, pose.slotsGone [[slot, serial], ...] (core.lua), hello.slotsHeld on a reconnect.
local slotHolder = {}  -- pooled shape path -> object id that loaded it
local holderPath = {}  -- object id -> its pooled shape path
local objSlot = {}     -- object id -> { n = slot, serial, session, key } of the message it shows
local slotsGone = {}   -- { n, serial, session } to report (takeSlotsGone)
local spares = {}       -- key .. '|' .. shape -> { id, mat, anchor, session, folder, t } (hidden objects)
local spareQ, sH, sT = {}, 1, 0 -- spare keys, oldest first (entries already revived are skipped)
local nSpares = 0
local switching = false -- inside switchAnchor: the old anchor's tiles are not parked
local moving = {}       -- instance -> true while its z offset changes over time
local lossy = {}        -- anchorId -> true: one of its adds was dropped, ignore its removes
local block = nil       -- committed terrain block { cx, cy, x0, y0, x1, y1, floor?, cover? } (cover box; setBlock)
local anchorId = nil    -- current (committed) anchor
local session = nil     -- server session of the current anchor (switchAnchor; nil = not told)
local doneReceived = false
local rebaseFill = false -- replacing the old anchor, through far_done and the last required swap
local slowWait = 0       -- frames left in this anchor's import cooldown
local missingAsked = {} -- key -> clock when far_missing asked for it again (current anchor; groupReady)
local missingOut = nil  -- keys to ask for (takeMissing: core.lua sends far_missing), nil when none
-- Obligations (tq387 S13, DESIGN-COVER v2 slice 3; DESIGN-SLICE13 section 2): key -> { x0, y0, x1, y1 } (the current
-- frame) or { every = true }, for an add of a swap the server emitted that the mod holds no instance of once far_done is
-- in and nothing is queued (the server counts it shown: user report #1, 2026-11-28, 536 such adds). Old tiles under an
-- owed box stay through the sweep (and a far_remove, step 3) until the key is shown, a swap removes it, or its
-- withdrawal ends (`withdrawn`: a far_remove of the key, held to the next far_done, onDone). Never a key in `live`.
local owed = {}
-- The owed entries in the order they were owed (e.key; e.idx its place; e.dead once no longer owed): every walk of the
-- obligations goes in this order (the box tests and the switch's carry are then the same for the same input). Append
-- only within an epoch (DESIGN-COVER v3.1 section 5, 6c): an entry keeps its index, a dead one is never revived (owe()
-- of its key appends a new one), so an old tile's memo (the index tested so far, sweep) stays a proof. The list is
-- rebuilt only with a new epoch: a switch, clear, nothing owed any more (all dead), or owe() finding more than 16 dead
-- and over half the list dead (slice 4's compaction; Codex 6c round 1 P2: else onDone's walk grew without bound).
local owedList, nOwedDead = {}, 0
local epoch = 0         -- bumped whenever owedList is rebuilt or old tiles' boxes move: every old tile's memo resets
local nWithdrawn = 0    -- owed entries with `withdrawn` (onDone walks owedList only when > 0)
-- A swap group older than a current-anchor far_remove of one of its adds never owes that key (nor takes its
-- withdrawal back): the server dropped it after that swap. swapN numbers the swaps (g.n); goneAt[key] = swapN at the
-- far_remove, kept while groups wait (emptied by the next swap with none waiting, a switch, clear).
local swapN = 0
local goneAt = {}
local oldHeld = false   -- the last sweep pass kept old tiles under owed boxes
local sweepDirty = false -- set by every owed write, far_done and a switch; cleared by a sweep (the pass's gate)
-- The sliced sweep pass (DESIGN-COVER v3.1 section 5, 6c): oldList = the old tiles ({ k, o }) by seq, sorted once per
-- epoch (at its first pass; `old` gains tiles only at a switch); passAt = the cursor (the next undecided entry; nil: no
-- pass); sweepBudget = the pass's box tests + visits left in frame budgetAt (M.SWEEP_TESTS_FRAME at a frame's first
-- use). Step 3's owed hold takes no part in it (Codex 6c round 1 P1: a removal it deferred ran after its box was gone).
local oldList, passAt, passVisited, passKept = nil, nil, nil, 0
local sweepBudget, budgetAt = 0, nil
local trackPairs, pairT, pairMax, pairEpoch = false, nil, 0, nil -- (tests: _trackPairs; the max tests of one pair)
local seqN = 0          -- arrival counter of far_tile messages
local serial = 0        -- object name counter
local clock = 0         -- s, transition clock (advanced by update)

-- (TRACE_TAIL, tq527: a traced teleport run's far-swap lines, at most one a second each; off = one boolean test where
-- the line already runs. On: require('beamngEarth/farfield').setTraceTail(true) from run_lua, teleport_time.py --trace-tail)
local traceTail = false
local traceGroupAt, traceNoAt, traceNoSeen = -1e9, -1e9, {}
local traceBase = false -- true: the next update takes the governor's refusal counts as the baseline
function M.setTraceTail(on)
  traceTail = on == true
  traceGroupAt, traceNoAt, traceNoSeen, traceBase = -1e9, -1e9, {}, traceTail
end
local frameN = 0        -- update calls (the peekImport candidate list is built once per this)
local materialChecked = false
local nearVisual = 'terrain' -- 'terrain' | 'mesh' | 'detail' (server hello; survives forget(): a server setting)
local rawView = false        -- detail mode, dev tools: the tiles are the ground (the block hidden by core)
local anchorObj = nil        -- the current anchor (geodesy): global tiles are placed into its world (setAnchor)

-- The tiles use the mesh-mode layout and rules (import order, old-anchor drops, the exact-ground metric).
local function meshLayout() return nearVisual ~= 'terrain' end
-- The TerrainBlock is the visible near ground: tiles under it are covered.
local function blockShown() return nearVisual == 'terrain' or (nearVisual == 'detail' and not rawView) end
-- Level of the tiles the server forces under the block: L0 (terrain mode, 256 m grid) or L-1 (detail).
local function forcedLevel() return nearVisual == 'detail' and -1 or 0 end
local counters = { imports = 0, failed = 0, crossovers = 0, instant = 0, pops = 0, textured = 0, materials = 0,
  capWaits = 0, oldCovered = 0, exactFrames = 0, exactMiss = 0, retex = 0, retexStale = 0, retexFailed = 0,
  parked = 0, revived = 0, partialExact = 0, partialBound = 0, stripNoTop = 0 }
local exactLevel = M.EXACT_LEVEL
local under = { level = nil, old = false, miss = false } -- the tile under the player, last update
-- Previous anchors whose tiles may still be shown, newest first: { anchor, invs = inverse transforms
-- from the current frame back to that anchor's plane, applied in order } (the player lookup).
local oldFrames = {}
local lastFrame = { units = 0, moving = 0 }
local watcher = nil     -- dev tools observer (setWatcher), nil = none
local frozen = false    -- dev tools: swap groups wait (setFrozen)

-- A previous anchor's tile: session and anchor qualify the key (a restarted server reuses ids).
local function oldKey(s, a, key) return tostring(s) .. ':' .. tostring(a) .. '/' .. key end

-- The session folder of a VFS path written by the server ('/temp/beamngEarth/<session>/...'), or nil.
function M.folderOf(path)
  return type(path) == 'string' and path:match('^/temp/beamngEarth/([^/]+)/') or nil
end

-- folderOf memoised for heldSessions, which runs on every pose (2 Hz) over every material's texture: ~11k
-- string matches cost ~8 ms a pose at 100 mph in Manhattan (2026-10-18); a lookup per path instead. Cleared when it
-- grows past FOLDER_MEMO_MAX paths (a long session's dropped tiles).
local FOLDER_MEMO_MAX = 60000
local folderMemo, folderMemoN = {}, 0
local function folderOfMemo(path)
  local f = folderMemo[path]
  if f == nil then
    f = M.folderOf(path) or false
    if type(path) == 'string' then
      if folderMemoN >= FOLDER_MEMO_MAX then folderMemo, folderMemoN = {}, 0 end
      folderMemo[path], folderMemoN = f, folderMemoN + 1
    end
  end
  return f or nil
end

local function deleteById(id)
  local o = scenetree.findObjectById(id)
  if o then o:delete() end
  local p = holderPath[id]
  if p then
    holderPath[id] = nil
    if slotHolder[p] == id then slotHolder[p] = nil end
  end
  local os_ = objSlot[id]
  if os_ then
    objSlot[id] = nil
    slotsGone[#slotsGone + 1] = { os_.n, os_.serial, os_.session }
  end
  if watcher then watcher.onRemove(id) end
end

-- Is the shape path a pooled one (re-used by later tiles)? Its slot number.
function M.pooledShape(path) return type(path) == 'string' and path:find('/slot_%d+%.cdae$') ~= nil end
local function slotOf(path) return tonumber(type(path) == 'string' and path:match('/slot_(%d+)%.cdae$') or nil) end

-- An instance that never got an object is gone: its far_tile's slot is reported as such.
local function instGone(inst)
  local n = inst.slotSerial and slotOf(inst.shape)
  if n then slotsGone[#slotsGone + 1] = { n, inst.slotSerial, inst.session } end
  inst.slotSerial = nil
end

-- The [slot, serial] pairs gone since the last call, for the server session `sess` (others are dropped: another
-- server's slots).
function M.takeSlotsGone(sess)
  if #slotsGone == 0 then return nil end
  local out = {}
  for _, g in ipairs(slotsGone) do
    if g[3] ~= nil and g[3] == sess then out[#out + 1] = { g[1], g[2] } end
  end
  slotsGone = {}
  return #out > 0 and out or nil
end

-- Every [slot, serial] the mod still holds for server session `sess` (hello after a reconnect): objects, and
-- instances not spawned yet.
function M.slotsHeld(sess)
  local out = {}
  for _, o in pairs(objSlot) do
    if o.session == sess then out[#out + 1] = { o.n, o.serial } end
  end
  for _, set in ipairs({ pending, live, old }) do
    for _, inst in pairs(set) do
      local n = not inst.id and inst.slotSerial and slotOf(inst.shape)
      if n and inst.session == sess then out[#out + 1] = { n, inst.slotSerial } end
    end
  end
  return out
end

local function getObj(inst) return inst.id and scenetree.findObjectById(inst.id) end
local park -- (inst) -> true if kept as a spare (defined with the spares below)
local switchAnchor -- M.switchAnchor's body (it runs with parking off)

-- TSStatic visibility: setHidden as in levels/smallgrid/mainLevel.lua:27; the field otherwise.
local function setHidden(o, h)
  if o.setHidden then o:setHidden(h) else o.hidden = h end
end

-- Static far-tile material (design 6.2). Our level loads every *materials.json under its folder at
-- level load (lua/ge/server/server.lua:199-213), so this only matters in other levels (testing).
-- It must exist before the first tile: a Material with mapTo = the shape's material name overrides
-- the shape's own (probe P2).
local function ensureMaterial()
  if materialChecked then return end
  materialChecked = true
  if scenetree.findObject(M.MATERIAL) then return end
  if FS:fileExists(M.MATERIALS_FILE) then
    log('I', 'beamngEarth', 'loading far-tile material from ' .. M.MATERIALS_FILE)
    loadJsonMaterialsFile(M.MATERIALS_FILE)
  else
    log('W', 'beamngEarth', 'far-tile material file missing: ' .. M.MATERIALS_FILE)
  end
end

------------------------------------------------------------------------------------------
-- instances

-- A global tile placed into anchor a's world (geotile.placement at its pivot, rigid) and its footprint: the AABB of
-- its quad there.
-- The AABB (x0, y0, x1, y1) of global tile (z, x, y)'s quad in anchor a's world.
local function quadBox(a, z, x, y)
  local q = geotile.quad(a, z, x, y)
  return min(q[1][1], q[2][1], q[3][1], q[4][1]), min(q[1][2], q[2][2], q[3][2], q[4][2]),
    max(q[1][1], q[2][1], q[3][1], q[4][1]), max(q[1][2], q[2][2], q[3][2], q[4][2])
end
local function placeGlobal(inst, a)
  local g = inst.global
  if not g or not a then return end
  local pl = geotile.placement(g.frame, a, 0, 0, g.pz)
  local xf = geodesy.transformOf(pl.r, pl.t)
  inst.x, inst.y, inst.z = xf:apply(0, 0, g.pz)
  inst.qx, inst.qy, inst.qz, inst.qw = xf:beamngQuat()
  inst.rotated = true
  inst.x0, inst.y0, inst.x1, inst.y1 = quadBox(a, g.z, g.x, g.y)
end
M._placeGlobal = placeGlobal

-- (z, x, y) of a global key 'm<z>_<x>_<y>', or nil.
function M.parseGlobal(key)
  local z, x, y = tostring(key):match('^m(%d+)_(%-?%d+)_(%-?%d+)$')
  if not z then return nil end
  return tonumber(z), tonumber(x), tonumber(y)
end

local function newInst(msg, seq)
  local inst = M._newInst(msg, seq)
  local poly = type(msg.poly) == 'table' and msg.poly or nil
  if poly and #poly >= 6 then -- a piece's / a global tile's footprint
    local x0, y0, x1, y1 = huge, huge, -huge, -huge
    for k = 1, #poly - 1, 2 do
      local px, py = tonumber(poly[k]) or 0, tonumber(poly[k + 1]) or 0
      x0, y0, x1, y1 = min(x0, px), min(y0, py), max(x1, px), max(y1, py)
    end
    inst.x0, inst.y0, inst.x1, inst.y1 = x0, y0, x1, y1
    inst.polyBox = true -- (an AABB of a turned polygon, not its footprint: dropCoveredOld counts no such tile)
  end
  local z, gx, gy = M.parseGlobal(msg.key)
  if z and type(msg.frame) == 'table' then
    local fr = geotile.frameOf(msg)
    if fr then
      inst.global = { z = z, x = gx, y = gy, frame = fr, pz = inst.z }
      inst.anchor = M.GLOBAL_AID
      placeGlobal(inst, anchorObj)
    end
  end
  return inst
end

function M._newInst(msg, seq)
  local level = tonumber(msg.level) or 0
  local size = lattice.L0 * 2 ^ level
  local x, y, z = tonumber(msg.pos[1]) or 0, tonumber(msg.pos[2]) or 0, tonumber(msg.pos[3]) or 0
  return {
    key = tostring(msg.key), level = level, shape = msg.shape, seq = seq, anchor = msg.anchorId,
    x = x, y = y, z = z, qx = 0, qy = 0, qz = 0, qw = 1, rotated = false,
    x0 = x, y0 = y, x1 = x + size, y1 = y + size, -- footprint (AABB in the current frame)
    err = tonumber(msg.err) or crossover.defaultErr(level),
    sink = tonumber(msg.sink),
    prefetch = msg.state == 'prefetch',
    -- per-tile imagery material (protocol 4); nil = the static far material (protocol 3 tile)
    material = type(msg.material) == 'string' and msg.material ~= '' and msg.material or nil,
    texture = type(msg.texture) == 'string' and msg.texture or nil,
    detail = msg.detail == true,
    tex = tonumber(msg.tex), -- texture px (FORMAT 4); nil from a FORMAT 3 server
    slotSerial = tonumber(msg.slotSerial), -- a pooled shape file's send serial (server/matslots.py)
    mat = nil, matFailed = false, -- mat: the material name this instance holds a reference to
    id = nil, queued = true, loaded = false, failed = false, shown = false, doomed = false,
    cover = 'none', coverOff = 0, coverHide = false, coverAnim = nil, -- cover state and its target
    grp = nil,                                                       -- { g, role = 'add'|'remove' }
    off = 0, hidden = true,                                          -- what the object has now
  }
end

-- Governor unit kind of an import: a .cdae with its own imagery texture costs more (texture load,
-- ~3 ms in-game) than one on the shared static material (~1.9 ms); with FORMAT 4 the texture size
-- picks the kind (cdaeTex128/256/512, governor.texKind).
local function kindOf(inst)
  if not inst.shape:lower():match('%.cdae$') then return 'dae' end
  return inst.material and governor.texKind(inst.tex) or 'cdae'
end

-- Drop the instance's material reference (an object that never spawned, or failed to).
local function releaseMat(inst)
  if inst.mat then
    satmat.unref(inst.mat)
    inst.mat = nil
  end
end

local function writePos(o, inst, off)
  if inst.rotated then
    o:setPosRot(inst.x, inst.y, inst.z + off, inst.qx, inst.qy, inst.qz, inst.qw)
  else
    o:setPosition(vec3(inst.x, inst.y, inst.z + off))
  end
end

-- Ground shadows must agree on both sides of the block. Only visit existing shapes on a setting
-- change. Hidden spares take the current setting when revived.
M.castShadows = true
function M.setCastShadows(on)
  if M.castShadows == on then return end
  M.castShadows = on
  local value = on and '1' or '0'
  for _, set in ipairs({ live, pending, old }) do
    for _, inst in pairs(set) do
      local o = getObj(inst)
      if o then o:setField('castShadows', 0, value) end
    end
  end
end

-- Revive a spare of this tile (same key and shape file, same anchor and session): no import.
local function revive(inst)
  local k = inst.key .. '|' .. inst.shape
  local sp = spares[k]
  if not sp or sp.anchor ~= inst.anchor or sp.session ~= inst.session then return false end
  local o = scenetree.findObjectById(sp.id)
  spares[k], nSpares = nil, nSpares - 1
  if not o then return false end
  if sp.mat then satmat.unref(sp.mat) end      -- the new instance holds its own reference
  o:setField('castShadows', 0, M.castShadows and '1' or '0')
  inst.id, inst.loaded, inst.off, inst.hidden = sp.id, true, 0, true
  if objSlot[sp.id] and inst.slotSerial then objSlot[sp.id].serial = inst.slotSerial end -- the newer send's
  inst.slotSerial = nil
  writePos(o, inst, 0)
  counters.revived = counters.revived + 1
  if watcher then watcher.onAdd(inst) end
  return true
end

-- A set's instances in arrival order (seq): deletions in a deterministic order, not pairs()' hash order.
local function bySeq(set)
  local t = {}
  for _, inst in pairs(set) do t[#t + 1] = inst end
  table.sort(t, function(a, b) return a.seq < b.seq end)
  return t
end

local freeSlot -- (path, id): the object still holding a pooled shape path let go of it (defined with the spares)

local function spawn(inst)
  if revive(inst) then return end
  ensureMaterial()
  if M.pooledShape(inst.shape) and slotHolder[inst.shape] then freeSlot(inst.shape, slotHolder[inst.shape], inst.key) end
  if not FS:fileExists(inst.shape) then
    log('W', 'beamngEarth', 'far tile shape missing: ' .. inst.shape)
    inst.failed = true
    return
  end
  -- TSStatic setup as in probes/p5_tsstatic.lua / util/procTrack.lua:1278-1291. collisionType 'None'
  -- keeps it out of the static collision rebuild. Created hidden (P6), placed at its true height.
  require('beamngEarth/texdbg').log('farShape', inst.shape, inst.material)
  local o = createObject('TSStatic')
  o:setField('shapeName', 0, inst.shape)
  if not M.castShadows then o:setField('castShadows', 0, '0') end
  o:setField('collisionType', 0, 'None')
  o:setField('decalType', 0, 'None')
  -- dynamic (as the game's own runtime traffic signals): a static object added redraws the sun's cached shadow map
  -- (~6 ms, RenderShadows), and the tiles streaming in while driving did it 10-20 times a second, the engine's
  -- smoothed clock turning each into a slow-down and catch-up (the user, 2026-10-22: "a consistant pulse in the games
  -- flow"; 80 mph on I-10: 20.8 -> 6.6 redraws a second with the road tiles dynamic too). Collision is the same
  o:setField('dynamic', 0, 'true')
  o.canSave = false
  o.hidden = true
  o:setPosition(vec3(inst.x, inst.y, inst.z))
  serial = serial + 1
  o:registerObject('bngEarthFar_' .. serial .. '_' .. (inst.key:gsub('[^%w_]', '_')))
  scenetree.MissionGroup:addObject(o)
  if inst.rotated then writePos(o, inst, 0) end -- (a global tile: its placement's rotation)
  inst.id, inst.loaded, inst.off, inst.hidden = o:getID(), true, 0, true
  if M.pooledShape(inst.shape) then
    slotHolder[inst.shape], holderPath[inst.id] = inst.id, inst.shape
    if inst.slotSerial then
      objSlot[inst.id] = { n = slotOf(inst.shape), serial = inst.slotSerial, session = inst.session, key = inst.key }
      inst.slotSerial = nil -- the object reports it now
    end
  end
  counters.imports = counters.imports + 1
  if watcher then watcher.onAdd(inst) end
end

-- Cover state of a footprint against the committed block: 'none', 'partial', 'edge' or 'interior'. In mesh
-- mode the block is invisible, so nothing is covered.
-- Inside the drawn block no far geometry may stand above the block's surface (the user, 2026-11-21: "im driving through
-- the old lod terrain sometimes with the solid ground being under it"). The server's `sink` is measured against the far
-- tile's own 2 m lattice, not against the block in use: a provisional block (no road grading, its L0 roads flattened),
-- a block graded since the tile was made and the block's 1 m samples between lattice points all lie lower in places,
-- so a sunk edge-ring tile stood through road cuts. Now:
--   'interior': every covered tile but those along the N/E boundary, hidden (the block draws all of their ground);
--   'edge': a covered tile along the block's N or E boundary, the under-floor of the 1-2 m strip past the block's
--     collidable width (lattice.lua): its top (the object's box) sunk under the block's floor (the terrain message's
--     zBase, <= every sample of the block), so no part of it can reach the block's surface (without a floor or a box:
--     the server's sink, as before; without that either, hidden);
--   'partial': a coarse tile across the block's edge (below): sunk by the server's exact cover sink against this block
--     (the terrain message's `cover`, server Connection.far_cover) when it sent one, else by the error bound.
M.PARTIAL_SINK_K = 1.2     -- a 'partial' tile sinks at least this many times its error (the crossover bound's factor) ...
M.PARTIAL_SINK_M = 0.3     -- ... plus this (m)
M.FLOOR_MARGIN = 0.5       -- m: an 'edge' tile's top this far under the block's floor
local function visibleCover(c) return c == 'none' or c == 'partial' end
local function coverOf(inst)
  local b = block
  if not b or not blockShown() then return 'none' end
  local e = 0.01
  if inst.x0 < b.x0 - e or inst.y0 < b.y0 - e or inst.x1 > b.x1 + e or inst.y1 > b.y1 + e then
    -- across the block's edge: 'partial' (sunk under the terrain, still seen outside the block). A hard
    -- commit (follow.HARD_COMMIT_DIST: the ground under the car first) does not wait for the far field to split
    -- these, and on a Steam Deck at 80 mph one straddled the block most of the time, its coarse hills standing
    -- through the near terrain round the car (GitHub #46)
    if inst.x0 < b.x1 - e and b.x0 + e < inst.x1 and inst.y0 < b.y1 - e and b.y0 + e < inst.y1 then return 'partial' end
    return 'none'
  end
  -- (the strip past the collidable width is on the N and E sides only: the S/W edge ring is all block ground)
  return (inst.x1 > b.x1 - e or inst.y1 > b.y1 - e) and 'edge' or 'interior'
end

-- The highest point of a loaded tile's mesh at offset 0 (its object's world box), nil when unknown. Kept once known, over
-- its position (a rebase moves both; its tilt over 10 km changes a 128 m tile's top by < 0.2 m, inside FLOOR_MARGIN):
-- the shape never changes under an instance (a new shape is a new instance).
local function tileTop(inst)
  local t = inst.topRel
  if t == nil then
    local o = inst.loaded and not inst.failed and getObj(inst)
    if o and o.getWorldBox then
      local ok, wb = pcall(o.getWorldBox, o)
      local z = ok and wb and wb.maxExtents and tonumber(wb.maxExtents.z)
      if z and z == z and abs(z) < 1e7 then t = z - (inst.off or 0) - inst.z end
    end
    inst.topRel = t
  end
  return t and inst.z + t
end

-- The server's exact sink of a partial tile against the block in use (nil: none sent for it).
local function exactSink(inst)
  local c = block and block.cover
  if not c or inst.anchor ~= anchorId or inst.session ~= session or live[inst.key] ~= inst then return nil end
  return tonumber(c[inst.key])
end

-- Target z offset and hidden flag for a cover state.
local function coverTarget(inst, cover)
  if cover == 'none' then return 0, false end
  if cover == 'partial' then
    local bound = M.PARTIAL_SINK_K * (inst.err or 0) + M.PARTIAL_SINK_M
    local x = exactSink(inst)
    return -(x and max(x, M.PARTIAL_SINK_M) or bound), false
  end
  if cover == 'interior' then return -(inst.sink or M.HIDE_DEPTH), true end
  local fl, top = block and block.floor, nil
  if fl then top = tileTop(inst) end
  if top then return min(-(inst.sink or 0), fl - M.FLOOR_MARGIN - top), false end
  -- (no floor, no box: the server's sink as before; without one either, hidden rather than risk poking through)
  if inst.sink then return -inst.sink, false end
  return -M.HIDE_DEPTH, true
end

-- Current cover offset (ends a finished cover animation).
local function coverOffNow(inst)
  local a = inst.coverAnim
  if not a then return inst.coverOff end
  local t = clock - a.t0
  if t >= a.dur then
    inst.coverAnim = nil
    return inst.coverOff
  end
  return crossover.ramp(a.from, inst.coverOff, t, a.dur)
end

local function groupOffNow(inst)
  local r = inst.grp
  if not r then return 0 end
  local t = clock - r.g.t0
  if r.role == 'add' then return crossover.addOffset(r.g.dIn, t) end
  return crossover.removeOffset(r.g.dOut, t)
end

-- Bring the object in line with the instance state: z offset, then visibility.
local function refresh(inst)
  if inst.doomed then return end
  local o = getObj(inst)
  if not o then return end
  local off = coverOffNow(inst) + groupOffNow(inst) + (inst.standInOff or 0)
  local hide = (not inst.shown) or (inst.coverHide and not inst.coverAnim)
  if abs(off - inst.off) > 1e-4 then
    writePos(o, inst, off)
    inst.off = off
  end
  if hide ~= inst.hidden then
    setHidden(o, hide)
    inst.hidden = hide
  end
end

-- Take an instance out of the field; its object goes through the delete queue.
-- A spare goes to the delete queue (evicted, or every spare at a rebase / anchor switch).
local function dropSpare(k)
  local sp = spares[k]
  if not sp then return end
  spares[k], nSpares = nil, nSpares - 1
  doomed[#doomed + 1] = sp.id
  doomedAnchor[sp.id], doomedSession[sp.id], doomedFolder[sp.id] = sp.anchor, sp.session or false, sp.folder or false
  if sp.mat then matOf[sp.id] = sp.mat end
end

-- The object holding a pooled shape path that a new tile is about to load: a spare is dropped and a doomed
-- object deleted now (the delete queue skips it later and releases its material then); one still shown (the
-- server re-used the path too early) is left, with a warning.
freeSlot = function(path, id, key)
  local os_ = objSlot[id]
  if os_ and os_.key == key and not doomedAnchor[id] then
    local spare = false
    for _, sp in pairs(spares) do if sp.id == id then spare = true; break end end
    if not spare then return end -- the same tile sent again while its object is shown: the same file
  end
  for k, sp in pairs(spares) do
    if sp.id == id then
      dropSpare(k)
      break
    end
  end
  if doomedAnchor[id] ~= nil then
    deleteById(id)
    counters.slotFreed = (counters.slotFreed or 0) + 1
  elseif scenetree.findObjectById(id) then
    counters.slotBusy = (counters.slotBusy or 0) + 1
    log('W', 'beamngEarth', 'far tile shape ' .. path .. ' loaded again while another tile shows it')
    holderPath[id], slotHolder[path] = nil, nil
  else
    holderPath[id], slotHolder[path] = nil, nil
  end
end

local function dropAllSpares()
  for k in pairs(spares) do dropSpare(k) end
  spareQ, sH, sT = {}, 1, 0
end

-- Keep a removed tile of the current anchor as a hidden spare (lazy unloading). Returns true if kept.
park = function(inst)
  if switching or M.SPARE_MAX <= 0 or not inst.loaded or inst.failed or inst.anchor ~= anchorId
    or inst.session ~= session then
    return false
  end
  local o = getObj(inst)
  if not o then return false end
  if not inst.hidden then setHidden(o, true); inst.hidden = true end
  local k = inst.key .. '|' .. inst.shape
  if spares[k] then dropSpare(k) end           -- an older copy of the same tile
  spares[k] = { id = inst.id, mat = inst.mat, anchor = inst.anchor, session = inst.session,
    folder = M.folderOf(inst.shape), t = clock }
  inst.mat = nil
  nSpares = nSpares + 1
  sT = sT + 1; spareQ[sT] = k
  counters.parked = counters.parked + 1
  return true
end

local function doom(inst, hideNow)
  if inst.doomed then return end
  if hideNow and inst.id and not inst.hidden then
    local o = getObj(inst)
    if o then setHidden(o, true) end
    inst.hidden = true
  end
  inst.doomed, inst.grp, inst.coverAnim = true, nil, nil
  moving[inst] = nil
  if inst.queued then inst.queued = false; nQueued = nQueued - 1 end
  if inst.id and park(inst) then return end
  if inst.id then
    doomed[#doomed + 1] = inst.id
    doomedAnchor[inst.id] = inst.anchor
    doomedSession[inst.id] = inst.session or false
    doomedFolder[inst.id] = M.folderOf(inst.shape) or false
    if inst.mat then matOf[inst.id], inst.mat = inst.mat, nil end -- released once the object is deleted
  else
    releaseMat(inst)
    instGone(inst)
  end
end

-- Re-evaluate the cover state of a shown instance. animate: a tile that was visible and becomes
-- covered sinks over COVER_SINK_S (design 2.5 "terrain<->tile transitions use phase 2 only");
-- every other change is instant (a newly uncovered tile must be there in the commit frame).
local function applyCover(inst, animate)
  local c = coverOf(inst)
  local off, hide = coverTarget(inst, c)
  if c == inst.cover and off == inst.coverOff and hide == inst.coverHide then return false end
  local fromOff, wasVisible = coverOffNow(inst), (visibleCover(inst.cover) and not inst.hidden)
  local changed = c ~= inst.cover
  inst.cover = c
  inst.coverOff, inst.coverHide = off, hide
  if c == 'partial' then
    if exactSink(inst) then counters.partialExact = counters.partialExact + 1 else counters.partialBound = counters.partialBound + 1 end
  elseif c == 'edge' and not (block and block.floor and tileTop(inst)) then
    counters.stripNoTop = counters.stripNoTop + 1
  end
  -- (a deeper target of the same state, the block replaced in place: at once, it must be under the new block now)
  if animate and changed and wasVisible and c ~= 'none' and crossover.COVER_SINK_S > 0 then
    inst.coverAnim = { from = fromOff, t0 = clock, dur = crossover.COVER_SINK_S }
    moving[inst] = true
  else
    inst.coverAnim = nil
  end
  refresh(inst)
  return true
end

------------------------------------------------------------------------------------------
-- swap groups

-- The least fence of the pending main tiles by a walk (the memo's source; tests).
local function walkPendMin()
  local m = huge
  for _, inst in pairs(pending) do
    if not inst.prefetch then
      local f = inst.fenceSeq or inst.seq
      if f < m then m = f end
    end
  end
  return m
end
-- A far_remove received at seq s is due once s < this (every add received before it shown): the memo, walked once
-- after an invalidation.
local function minPendingSeq()
  if pendMin == nil then pendMin = walkPendMin() end
  return pendMin
end

-- Every add loaded (or failed). An add never received makes the group wait (no hole). Once the server said far_done
-- and nothing is loading, such an add is one the server counts as sent that the mod never had (the user's report #1,
-- 2026-11-28: big holes to the sky at the Stelvio, 536 such adds in one session's log, each group run without its add
-- and its removed tiles gone): it is asked for again (far_missing: the server forgets it as shown and sends it again)
-- and the group waits for it, the tiles it replaces still shown, up to MISSING_WAIT_S. Then it runs, but the tiles it
-- removes that lie over a missing add stay shown as stand-ins (sunk STANDIN_SINK_K x their error + STANDIN_SINK_M, so
-- the new tiles beside them draw over them), still asked for, until shown tiles cover each one whole (the add sent
-- again, or a later selection's tiles there): visible ground never goes without its replacement (Codex's review of
-- 61fc2e899: the timeout opened the hole again).
M.MISSING_WAIT_S = 15
-- The owed-only sweep pass's box tests + visits a frame (6c; 2000 proposed by DESIGN-COVER v3.1, to be set from bench
-- B1 so a frame's share stays under 0.2 ms): a pass of 2000 old tiles x 536 owed boxes runs over about 520 frames.
M.SWEEP_TESTS_FRAME = 2000
M.STANDIN_SINK_K, M.STANDIN_SINK_M = 1.2, 0.3
M.MISSING_ASK_S = 5     -- s before a key asked for and still missing is asked for again
-- The 3D map (map3d.lua: setPreview): a waiting group's tiles shown as each one loads, lifted over the coarse tiles
-- they will replace (the user, 2026-11-07: "it still takes way to long to load detailed terrain as i zoom in": a view's
-- new tiles waited, loaded but hidden, for their whole group: ~125 of them for 15 s over Memphis, then one pop). The
-- group then starts as always and takes them from there (their offset back to its own).
M.PREVIEW_LIFT_MIN_M = 5
-- (0.03 drew the lifted tiles' skirts as dark lines on hillsides as the 3D map's detail steps came, Rapid City
-- 2026-11-07; a coarse tile showing through in places is the lesser evil)
M.PREVIEW_LIFT_EYE_SHARE = 0.008    -- at most this share of the eye's height (never seen from up there)
-- (on: the requested mode, the only thing the frame reads (previewPending / previewGroup); owed: a shutdown's tile
-- cleanup not yet finished. Kept apart (tq263 r263d): a shutdown that throws part way turns the preview off at once,
-- so the frames between attempts preview no new tile and show no hidden one again, and only the cleanup is retried)
local preview = {on = false, eye = 0, owed = false}

function M.setPreview(on, eye)
  preview.eye = tonumber(eye) or 0
  if on then preview.on, preview.owed = true, false return end   -- (tiles still previewed are wanted again)
  if not preview.on and not preview.owed then return end         -- (the closed map: nothing owed, no tile walk)
  preview.on, preview.owed = false, true
  -- (back to the swap's own rule: previewed tiles hidden until their group starts. Each field is recorded right
  -- after the engine call that made it true and before the next one (tq263 r263e): a failing writePos leaves the tile
  -- known hidden (a group start shows it again, refresh) and still flagged, so a retry redoes it and a reopened
  -- preview takes it again (previewGroup / previewPending reconsider a flagged tile that is hidden))
  for _, inst in pairs(pending) do
    if inst.preview then
      local o = getObj(inst)
      if o then setHidden(o, true) end
      inst.hidden = true
      if o then writePos(o, inst, 0) end
      inst.off, inst.preview = 0, nil
    end
  end
  preview.owed = false
end

local function previewGroup(g)
  local lift = g.previewLift
  if not lift then
    local errO = 0
    for _, key in ipairs(g.remove) do
      local r = live[key]
      if r and r.err then errO = max(errO, r.err) end
    end
    lift = max(M.PREVIEW_LIFT_MIN_M, min(2 * errO + M.PREVIEW_LIFT_MIN_M, preview.eye * M.PREVIEW_LIFT_EYE_SHARE))
    g.previewLift = lift
  end
  for _, key in ipairs(g.add) do
    local a = pending[key]
    if a and a.loaded and not a.failed and (not a.preview or a.hidden) and visibleCover(coverOf(a)) then
      local o = getObj(a)
      if o then          -- (each field recorded after its own call: a failing setHidden leaves the lift known)
        writePos(o, a, lift); a.off = lift
        setHidden(o, false); a.hidden, a.preview = false, true
      end
    end
  end
end

-- (and the loaded tiles no group names yet: the server announces a group once all its tiles are sent, and over
-- Manhattan ~420 loaded tiles waited for theirs, the view's ground missing under its buildings, 2026-11-07)
local function previewPending()
  local lift = max(M.PREVIEW_LIFT_MIN_M, min(200, preview.eye * M.PREVIEW_LIFT_EYE_SHARE * 0.5))
  for _, a in pairs(pending) do
    if a.loaded and not a.failed and (not a.preview or a.hidden) and not a.prefetch and visibleCover(coverOf(a)) then
      local o = getObj(a)
      if o then
        writePos(o, a, lift); a.off = lift
        setHidden(o, false); a.hidden, a.preview = false, true
      end
    end
  end
end

local function traceGroup(g)
  if clock - traceGroupAt < 1 then return end
  traceGroupAt = clock
  local missing = 0
  for _, key in ipairs(g.add) do
    local a = pending[key]
    if a then
      if not a.loaded and not a.failed then missing = missing + 1 end
    elseif not live[key] then missing = missing + 1 end
  end
  log('I', 'beamngEarth', string.format('tail group %s adds=%d removes=%d: %d tiles not loaded', tostring(g.id), #g.add,
    #g.remove, missing))
end

local function traceRefused(gov)
  if clock - traceNoAt < 1 then return end
  traceNoAt = clock
  local parts = {}
  for k, n in pairs(gov.stats and gov.stats.no or {}) do
    local d = n - (traceNoSeen[k] or 0)
    traceNoSeen[k] = n
    if d > 0 then parts[#parts + 1] = k .. '=+' .. d end
  end
  table.sort(parts)
  log('I', 'beamngEarth', 'tail far load refused: ' .. (next(parts) and table.concat(parts, ' ') or 'no new counts'))
end

local function traceBaseline(gov) -- (the governor persists across teleports: counts before the trace are not its refusals)
  traceBase = false
  for k, n in pairs(gov.stats and gov.stats.no or {}) do traceNoSeen[k] = n end
end

-- A far key's footprint (x0, y0, x1, y1) in the current frame, nil for a global tile's or a piece's (a plain 'L_i_j').
local function keyBox(key)
  local l, i, j = tostring(key):match('^(%-?%d+)_(%-?%d+)_(%-?%d+)$')
  if not l then return nil end
  local S = lattice.L0 * 2 ^ tonumber(l)
  return tonumber(i) * S, tonumber(j) * S, (tonumber(i) + 1) * S, (tonumber(j) + 1) * S
end

-- An owed key's box in the current frame: a local key's square; a global key's quad AABB in the current anchor
-- (everywhere without one); any other key (a piece: no box from its key) everywhere.
local function owedBox(key)
  local x0, y0, x1, y1 = keyBox(key)
  if x0 then return { x0, y0, x1, y1 } end
  local z, gx, gy = M.parseGlobal(key)
  if z and anchorObj then return { quadBox(anchorObj, z, gx, gy) } end
  return { every = true }
end
-- (idempotent; owing a withdrawn key again takes the withdrawal back: only a swap newer than the far_remove does, goneFor;
-- a box given for a key owed everywhere narrows that entry in place, keeping its owedList place (a failed piece's
-- footprint: Codex round 1 P2 on slice 4, test_farfield_failedadd F10); a dead entry is never in `owed`)
local function owe(key, box)
  local e = owed[key]
  if e then
    if e.withdrawn then e.withdrawn = nil; nWithdrawn = nWithdrawn - 1; sweepDirty = true end
    if box and not box.every and e.every then -- (box first: groupReady owes each missing key every frame, no box read)
      e.every, e[1], e[2], e[3], e[4] = nil, box[1], box[2], box[3], box[4]
      e.gen = (e.gen or 0) + 1 -- (the tiles it held test it again: sweep's memo)
      sweepDirty = true
    end
    return
  end
  -- (compaction: a new epoch, every old tile's memo resets; owe() is never called during a walk of owedList)
  if nOwedDead > 16 and nOwedDead * 2 > #owedList then
    local live = {}
    for _, d in ipairs(owedList) do if not d.dead then live[#live + 1] = d; d.idx = #live end end
    owedList, nOwedDead, epoch = live, 0, epoch + 1
  end
  e = box or owedBox(key)
  e.key = key
  owed[key] = e
  owedList[#owedList + 1] = e
  e.idx = #owedList
  sweepDirty = true
end
local function unowe(key)
  local e = owed[key]
  if not e then return end
  if e.withdrawn then nWithdrawn = nWithdrawn - 1 end
  owed[key], e.dead, nOwedDead = nil, true, nOwedDead + 1
  if next(owed) == nil then owedList, nOwedDead, epoch = {}, 0, epoch + 1 end
  sweepDirty = true
end

-- (the group g was sent before a far_remove of key: it does not owe it)
local function goneFor(g, key)
  local n = goneAt[key]
  return n ~= nil and n >= (g.n or 0)
end

local function groupReady(g)
  local missing = false
  for _, key in ipairs(g.add) do
    local a = pending[key]
    if a then
      if not a.loaded and not a.failed then return false end
    elseif not live[key] then
      if not (doneReceived and nQueued == 0) then return false end
      missing = true
    end
  end
  if not missing then return true end
  g.missingAt = g.missingAt or clock
  local late = clock - g.missingAt >= M.MISSING_WAIT_S -- (runs, its old tiles over the missing ones kept: startGroup)
  for _, key in ipairs(g.add) do
    if not pending[key] and not live[key] then
      -- (from the first frame seen missing: old tiles under it are held from now on, not from the timeout)
      if not goneFor(g, key) then owe(key) end
      local t = missingAsked[key]
      if not t or clock - t >= M.MISSING_ASK_S then
        missingAsked[key] = clock
        missingOut = missingOut or {}
        missingOut[#missingOut + 1] = key
        counters.missingAsked = (counters.missingAsked or 0) + 1
      end
    end
  end
  return late
end

-- Stand-ins (groupReady's timeout): shown tiles the server counts as gone, kept over a missing add's footprint.
local standIns = {}     -- instance -> true

-- Drop every stand-in that shown tiles (not stand-ins, settled, not failed, not doomed) cover whole now. Their footprints do not
-- overlap each other (a selection tiles the plane once), so the covered area is the sum of the overlaps.
local function dropCoveredStandIns()
  if next(standIns) == nil then return end
  local drop = {}
  for r in pairs(standIns) do
    if r.doomed or live[r.key] ~= r then
      drop[#drop + 1] = r
    else
      local area, need = 0, (r.x1 - r.x0) * (r.y1 - r.y0)
      for _, l in pairs(live) do
        -- (l.standIn: a stand-in carried across a switch is out of `standIns` but no cover either - Codex round 1 P1 on
        -- slice 4, test_farfield_failedadd F9)
        if l ~= r and not standIns[l] and not l.standIn and l.shown and not l.failed and l.grp == nil and not l.doomed
            and l.x0 < r.x1 and r.x0 < l.x1 and l.y0 < r.y1 and r.y0 < l.y1 then
          area = area + (min(l.x1, r.x1) - max(l.x0, r.x0)) * (min(l.y1, r.y1) - max(l.y0, r.y0))
        end
      end
      if area >= need * (1 - 1e-9) then drop[#drop + 1] = r end
    end
  end
  table.sort(drop, function(a, b) return a.seq < b.seq end)     -- (deterministic delete order)
  for _, r in ipairs(drop) do
    standIns[r] = nil
    if live[r.key] == r then live[r.key] = nil end
    if not r.doomed then
      doom(r, true)
      counters.standInsDropped = (counters.standInsDropped or 0) + 1
    end
  end
end

-- The keys to ask the server for again (far_missing), once each; nil when none. (core.lua, with the pose.)
function M.takeMissing()
  local out = missingOut
  missingOut = nil
  return out
end

-- In view (camera cone + margin, at any distance) and the nearest distance, over instances.
local function inView(list, cam, delta)
  if not cam then return true, 0 end
  local any, nearest = false, huge
  for _, inst in ipairs(list) do
    local cx, cy, cz, r = crossover.tileSphere(inst.x0, inst.y0, inst.x1, inst.y1, inst.z, delta)
    local vis, d = crossover.sphereInView(cam, cx, cy, cz, r)
    if d < nearest then nearest = d end
    if vis then any = true end
  end
  return any, nearest
end

-- Mesh mode, after a rebase: the previous anchor's tiles stay until the server far_removes them,
-- and a far_remove waits until every tile received before it is shown - often the whole reload
-- (~10 s). Near the player that is a second ground z-fighting with the new one (the old L-1 / L-2
-- surfaces are not the new physics lattice). So a previous anchor's tile that settled
-- current-anchor tiles (shown at their true height, not failed, not in a crossover) cover
-- completely goes at once. Safe: the current anchor's covered area never shrinks (every swap group
-- replaces its own footprint). Called with the tiles that just settled.
-- Only plain local squares count (exact and disjoint in the current frame): a global tile's or a piece's box is the
-- AABB of a turned quad, larger than its footprint, and two adjacent ones overlap: their sum passed 100% of an old tile
-- whose strip neither covered (Codex P1-1 on DESIGN-COVER v2, 107.4%; test_farfield_cover p1-1). Such an old tile
-- leaves by its far_remove, the sweep, or local tiles over all of it.
local function dropCoveredOld(adds)
  if oldCount == 0 or not meshLayout() or #adds == 0 then return end
  local drop = {}
  for k, o in pairs(old) do
    local hit = false
    for _, a in ipairs(adds) do
      if a.x0 < o.x1 and o.x0 < a.x1 and a.y0 < o.y1 and o.y0 < a.y1 then hit = true; break end
    end
    if hit and not o.doomed and o.grp == nil then
      local area = 0
      for _, l in pairs(live) do
        -- (not a stand-in: shown tiles lie inside it, so its area would count twice - tq387 C9 H3)
        if l.shown and not l.failed and l.grp == nil and not l.doomed and not standIns[l] and not l.global
            and not l.polyBox then
          local w = min(l.x1, o.x1) - max(l.x0, o.x0)
          local h = min(l.y1, o.y1) - max(l.y0, o.y0)
          if w > 0 and h > 0 then area = area + w * h end
        end
      end
      if area >= (o.x1 - o.x0) * (o.y1 - o.y0) * (1 - 1e-9) then drop[#drop + 1] = { k = k, o = o } end
    end
  end
  -- in arrival order (deterministic: the delete queue order does not depend on pairs())
  table.sort(drop, function(a, b) return a.o.seq < b.o.seq end)
  for _, d in ipairs(drop) do
    old[d.k] = nil
    oldCount = oldCount - 1
    doom(d.o, true)
    counters.oldCovered = counters.oldCovered + 1
  end
end

local function finishGroup(g)
  for _, a in ipairs(g.adds) do
    if a.grp and a.grp.g == g then
      a.grp = nil
      refresh(a)
      if not a.coverAnim then moving[a] = nil end
    end
  end
  for _, r in ipairs(g.rems) do doom(r, true) end
  if g.state == 'run' then activeGroups = activeGroups - 1 end
  g.state = 'done'
  dropCoveredOld(g.adds)
  for r in pairs(standIns) do refresh(r) end
  dropCoveredStandIns()
end

-- Shown global tiles whose local replacements were lost at a rebase (globalHalf): a previous anchor's tiles from here on,
-- drawn until the sweep. (Only before the new anchor's far_done, so no sweep pass has listed `old` yet.)
local function retire(keys)
  for _, key in ipairs(keys) do
    local r = live[key]
    if r then
      live[key], standIns[r], r.standIn, r.standInOff = nil, nil, nil, nil
      local k = oldKey(session, M.GLOBAL_AID, key)
      if old[k] then doom(old[k], true) else oldCount = oldCount + 1 end -- (the same ground, drawn by r)
      old[k] = r
      refresh(r)
    end
  end
  oldList, passAt, sweepDirty = nil, nil, true
end

-- Start a ready group. Returns false (nothing changed) when it must wait: it would cross over in
-- view within NEAR_POP_M while MAX_GROUPS crossovers already run (v1.3 D: the cap stays, but a near
-- in-view swap waits a few frames for a free slot instead of popping).
local function startGroup(g, cam)
  -- 1. plan, without changing any state
  -- what goes: the live instances of the removed keys, and any live instance an add replaces
  local rems, seen = {}, {}
  for _, key in ipairs(g.retire and {} or g.remove) do
    local r = live[key]
    if r and not seen[r] then rems[#rems + 1], seen[r] = r, true end
  end
  local adds, unknown, missing, failedAdds = {}, nil, {}, nil
  for _, key in ipairs(g.add) do
    local a = pending[key]
    if a then
      local cur = live[key]
      if a.failed then
        -- A failed add is no ground (tq387 slice 4): it never enters live, and the same key's live copy (healthy or a
        -- stand-in) is not replaced: it still draws the key (a failed retexture replacement is this case too).
        failedAdds = failedAdds or {}
        failedAdds[#failedAdds + 1] = a
      else
        if cur and not seen[cur] then rems[#rems + 1], seen[cur] = cur, true end
        adds[#adds + 1] = a
      end
    elseif not live[key] then
      unknown = key
      missing[#missing + 1] = key
    end
  end
  -- (an add still missing at the timeout, or failed: the removed tiles over it stay, stand-ins, until shown tiles cover
  -- them)
  if #missing > 0 or failedAdds then
    for _, key in ipairs(missing) do if not goneFor(g, key) then owe(key) end end
    local boxes, any = {}, false
    for _, key in ipairs(missing) do
      local x0, y0, x1, y1 = keyBox(key)
      if not x0 then any = true; break end
      boxes[#boxes + 1] = { x0, y0, x1, y1 }
    end
    -- a failed add's own box (a piece's poly AABB, a global's quad AABB), only when no live copy of its key is kept
    if failedAdds and not any then
      for _, a in ipairs(failedAdds) do
        local cur = live[a.key]
        if not cur or seen[cur] then boxes[#boxes + 1] = { a.x0, a.y0, a.x1, a.y1 } end
      end
    end
    local kept = {}
    for _, r in ipairs(rems) do
      local over = any
      for _, b in ipairs(boxes) do
        if over then break end
        over = r.x0 < b[3] and b[1] < r.x1 and r.y0 < b[4] and b[2] < r.y1
      end
      if over and not r.failed then
        r.standIn = true
        r.standInOff = -(M.STANDIN_SINK_K * (r.err or 0) + M.STANDIN_SINK_M)
        standIns[r] = true
        counters.standIns = (counters.standIns or 0) + 1
      else
        kept[#kept + 1] = r
      end
    end
    rems = kept
  end
  -- adds take their cover state at once; covered (or hidden) removes go at once (nothing to see)
  local visAdds, visRems, errN, errO = {}, {}, 0, 0
  for _, a in ipairs(adds) do
    if visibleCover(coverOf(a)) and not a.failed then
      visAdds[#visAdds + 1] = a
      errN = max(errN, a.err)
    end
  end
  for _, r in ipairs(rems) do
    if visibleCover(r.cover) and not r.hidden and r.grp == nil then
      visRems[#visRems + 1] = r
      errO = max(errO, r.err)
    end
  end
  local mode, dIn, dOut = 'instant', 0, 0
  -- Instant swaps need neither the amplitude bound nor a frustum test for every shape.
  if crossover.CROSS ~= 0 and (#visAdds > 0 or #visRems > 0) then
    local bound = crossover.delta(errN, errO)
    if #visAdds > 0 and #visRems > 0 and g.msgIn and g.msgOut then
      dIn, dOut = g.msgIn, g.msgOut
    else
      dIn, dOut = bound, bound
    end
    local all = {}
    for _, a in ipairs(visAdds) do all[#all + 1] = a end
    for _, r in ipairs(visRems) do all[#all + 1] = r end
    local vis, nearest = inView(all, cam, max(dIn, dOut))
    if #visRems == 0 and oldCount == 0 then
      mode = 'instant' -- nothing visible to cross over with (first fill)
    elseif not vis then
      mode = 'instant' -- C1: off-screen
    elseif activeGroups >= crossover.MAX_GROUPS then
      if nearest <= crossover.NEAR_POP_M then
        counters.capWaits = counters.capWaits + 1
        return false -- wait for a free slot (a crossover ends within 0.5 s)
      end
      mode = 'instant' -- over the cap and far: C1, a visible pop (stats; v1.3 D: every in-view swap should cross over)
      counters.pops = counters.pops + 1
    else
      mode = (#visRems == 0) and 'rise' or 'cross' -- rise: over a previous anchor's tiles
    end
  end

  -- 2. apply
  if g.retire then retire(g.remove) end
  if unknown then log('W', 'beamngEarth', 'far_swap ' .. tostring(g.id) .. ': unknown tile ' .. unknown) end
  for _, a in ipairs(adds) do
    pendSet(a.key, nil)
    if a.queued then a.queued = false; nQueued = nQueued - 1 end -- failed before its import
    live[a.key] = a
    a.split = nil
    a.shown = true
    a.cover = coverOf(a)
    a.coverOff, a.coverHide = coverTarget(a, a.cover)
  end
  for _, r in ipairs(rems) do
    if live[r.key] == r then live[r.key] = nil end
  end
  -- (an add shown, and a removed key the mod holds no tile of, are owed no longer: the server replaced the latter by
  -- this swap's adds, shown or owed in turn)
  if next(owed) then
    for _, a in ipairs(adds) do unowe(a.key) end
    for _, key in ipairs(g.remove) do if not live[key] then unowe(key) end end
  end
  -- a failed add leaves pending, its slot reported once (doom -> instGone); with no live copy of its key left it is
  -- owed with its own box (a global key: owedBox, its quad box in the current anchor): the old tiles under it stay
  if failedAdds then
    for _, a in ipairs(failedAdds) do
      pendSet(a.key, nil)
      doom(a, true)
      if not live[a.key] and not goneFor(g, a.key) then
        owe(a.key, not M.parseGlobal(a.key) and { a.x0, a.y0, a.x1, a.y1 } or nil)
      end
    end
  end
  local isVis = {}
  for _, r in ipairs(visRems) do isVis[r] = true end
  for _, r in ipairs(rems) do
    if not isVis[r] then doom(r, true) end
  end
  g.adds, g.rems, g.dIn, g.dOut = visAdds, visRems, dIn, dOut
  if mode == 'instant' then
    for _, a in ipairs(adds) do refresh(a) end
    for _, r in ipairs(visRems) do doom(r, true) end
    g.state = 'done'
    counters.instant = counters.instant + 1
    dropCoveredOld(visAdds)
    for r in pairs(standIns) do refresh(r) end
    dropCoveredStandIns()
    return true
  end
  g.t0, g.dur, g.mode, g.state = clock, crossover.duration(mode == 'cross'), mode, 'run'
  for _, a in ipairs(visAdds) do a.grp = { g = g, role = 'add' }; moving[a] = true end
  for _, r in ipairs(visRems) do r.grp = { g = g, role = 'remove' }; moving[r] = true end
  for _, a in ipairs(adds) do refresh(a) end -- unhidden at z - Delta: under the old surface
  activeGroups = activeGroups + 1
  counters.crossovers = counters.crossovers + 1
  return true
end

-- End every running transition at once (before a rebase transform or an anchor switch).
local function finishAll()
  for _, g in ipairs(groups) do
    if g.state == 'run' then finishGroup(g) end
  end
  for inst in pairs(moving) do
    inst.coverAnim = nil
    refresh(inst)
  end
  moving = {}
end

------------------------------------------------------------------------------------------
-- messages

-- A tile an arrived swap adds: a prefetched one is needed now, import it with the group's tiles.
local function wanted(k)
  local p = pending[k]
  if p and p.prefetch then
    p.prefetch = false
    nPendMain = nPendMain + 1
    if pendMin then pendMin = min(pendMin, p.fenceSeq or p.seq) end
    if p.queued then mT = mT + 1; mainQ[mT] = p end
  end
end

-- The global half of a swap that arrives after the switch, sent under the anchor before it (one still waiting at the
-- switch: carrySwaps). The server ran the swap when it sent it, and keeps global tiles across anchors: it never sends
-- that half again. Dropped with the local half, a global add stayed in `pending` for good (hidden, and its fence held
-- back every sweep and far_remove from then on, so the previous anchors' tiles added up at each rebase), and a global
-- remove stayed drawn for good. nil: the swap names no global tile.
-- All adds global: the swap as it was. Else the local adds are lost (the new anchor sends its own tiles there), so after
-- a rebase what it removes is kept as a previous anchor's tile until the sweep (g.retire, startGroup); after a teleport
-- (no rebaseFill: the previous ground is hidden at once) it just goes.
local function globalHalf(add, remove, msgIn, msgOut)
  local a, r, lost = {}, {}, false
  for _, k in ipairs(add) do if M.parseGlobal(k) then a[#a + 1] = k else lost = true end end
  for _, k in ipairs(remove) do if M.parseGlobal(k) then r[#r + 1] = k end end
  if #a == 0 and #r == 0 then return nil end
  for _, k in ipairs(a) do wanted(k) end
  counters.swapsLate = (counters.swapsLate or 0) + 1
  swapN = swapN + 1
  return { id = 'late', add = a, remove = r, state = 'wait', msgIn = not lost and msgIn or nil,
    msgOut = not lost and msgOut or nil, n = swapN, retire = lost and rebaseFill or nil }
end

function M.onTile(msg)
  if msg.anchorId ~= anchorId then -- late tile of a previous anchor (sent before our commit reached the server)
    if msg.anchorId ~= nil then lossy[msg.anchorId] = true end
    local n = tonumber(msg.slotSerial) and slotOf(msg.shape)
    if n then slotsGone[#slotsGone + 1] = { n, tonumber(msg.slotSerial), session } end -- never held
    return
  end
  if type(msg.pos) ~= 'table' or type(msg.shape) ~= 'string' or msg.key == nil then
    log('W', 'beamngEarth', 'bad far_tile ignored: ' .. tostring(msg.key))
    return
  end
  local key = tostring(msg.key)
  missingAsked[key] = nil
  local prev = pending[key]
  if prev then doom(prev, true) end -- re-sent before it was shown: the newer one wins
  seqN = seqN + 1
  local inst = newInst(msg, seqN)
  inst.session = session
  if inst.material then counters.textured = counters.textured + 1 end
  -- (a removal queued behind the first copy still waits for this one: the fence stays the first copy's)
  if prev then inst.fenceSeq = prev.fenceSeq or prev.seq end
  pendSet(key, inst)
  nQueued = nQueued + 1
  if inst.prefetch then
    pT = pT + 1; preQ[pT] = inst
  else
    mT = mT + 1; mainQ[mT] = inst
  end
end

function M.onSwap(msg)
  if msg.anchorId ~= anchorId then
    if msg.anchorId == nil or anchorId == nil then return end
    local function strs(t)
      local out = {}
      for _, k in ipairs(type(t) == 'table' and t or {}) do out[#out + 1] = tostring(k) end
      return out
    end
    groups[#groups + 1] = globalHalf(strs(msg.add), strs(msg.remove), tonumber(msg.dIn), tonumber(msg.dOut))
    return
  end
  if #groups == 0 and next(goneAt) ~= nil then goneAt = {} end -- (no older group left to read it)
  swapN = swapN + 1
  local g = { id = msg.id, add = {}, remove = {}, state = 'wait', msgIn = tonumber(msg.dIn), msgOut = tonumber(msg.dOut),
    n = swapN }
  for _, k in ipairs(type(msg.add) == 'table' and msg.add or {}) do
    k = tostring(k)
    g.add[#g.add + 1] = k
    wanted(k)
  end
  for _, k in ipairs(type(msg.remove) == 'table' and msg.remove or {}) do g.remove[#g.remove + 1] = tostring(k) end
  -- A quadtree split reveals all four children together. A hidden child can hold up the three
  -- visible ones. Rank them together, leaving large fills and unrelated groups in their usual order.
  if #g.remove == 1 and #g.add == 4 then
    for _, k in ipairs(g.add) do
      local p = pending[k]
      if p and p.queued then p.split = g end
    end
  end
  groups[#groups + 1] = g
end

function M.onRemove(msg)
  local key = tostring(msg.key)
  if msg.anchorId ~= anchorId then
    -- a previous anchor's tile, swapped out now that its area is covered in the new frame
    local ok = oldKey(session, msg.anchorId, key)
    local inst = old[ok]
    if inst and not inst.removing and not lossy[msg.anchorId] then
      inst.removing = true
      rT = rT + 1; removals[rT] = { inst = inst, seq = seqN, oldKey = ok }
    end
    -- (a global tile still loading, withdrawn just before the commit reached the server: it is kept across the switch)
    if #groups > 0 and M.parseGlobal(key) then goneAt[key] = swapN end -- (a waiting group does not owe it: goneFor)
    local p = pending[key]
    if p and p.global then
      pendSet(key, nil)
      doom(p, true)
    end
    return
  end
  -- (an owed key withdrawn: its box keeps holding the old tiles under it until the next far_done, when the server's
  -- new batch is pending, drawn or owed in turn - the withdrawal contract, DESIGN-SLICE13 section 3)
  local e = owed[key]
  if e and not e.withdrawn then
    e.withdrawn, nWithdrawn, sweepDirty = true, nWithdrawn + 1, true
    missingAsked[key] = nil
  end
  if #groups > 0 then goneAt[key] = swapN end -- (the groups waiting now do not owe it again: goneFor)
  local p = pending[key]
  if p then -- prefetch eviction (or an add withdrawn before it was shown)
    pendSet(key, nil)
    doom(p, true)
    return
  end
  local l = live[key]
  if l and not l.removing then
    l.removing = true
    rT = rT + 1; removals[rT] = { inst = l, seq = seqN }
  end
end

function M.onDone(msg)
  if msg.anchorId ~= anchorId then return end
  doneReceived, sweepDirty = true, true
  if nWithdrawn > 0 then -- (the withdrawals' hold ends here)
    for _, e in ipairs(owedList) do
      if e.withdrawn and not e.dead then owed[e.key], e.dead, nOwedDead = nil, true, nOwedDead + 1 end
    end
    nWithdrawn = 0
    if next(owed) == nil then owedList, nOwedDead, epoch = {}, 0, epoch + 1 end
  end
end

-- far_retex: point the tile's material at its re-rendered texture (time-sliced in update). The shown
-- instance and one still loading for the same key share the material (same name); both records take
-- the new file, so a material created later uses it too.
function M.onRetex(msg)
  local key, tex = msg.key ~= nil and tostring(msg.key), msg.texture
  if msg.anchorId ~= anchorId or not key or type(tex) ~= 'string' or tex == '' then
    counters.retexStale = counters.retexStale + 1
    return
  end
  -- Cliff colors are baked into vertices. A photo correction can therefore
  -- include a new shape at a distinct path; use the normal import/swap queue so
  -- the old surface remains visible until the replacement has loaded.
  local replacement = msg.replacement
  if type(replacement) == 'table' then
    local current = pending[key] or live[key]
    if not current or current.doomed or not satmat.isNewer(current.texture, tex)
        or replacement.anchorId ~= anchorId or tostring(replacement.key) ~= key
        or type(replacement.shape) ~= 'string' or replacement.shape == current.shape
        or type(replacement.pos) ~= 'table' or replacement.texture ~= tex then
      counters.retexStale = counters.retexStale + 1
      return
    end
    local waiting = pending[key] ~= nil
    replacement.state = current.prefetch and 'prefetch' or 'group'
    M.onTile(replacement)
    pending[key].retexture = true
    -- An already-pending tile belongs to a server swap (or is only prefetched).
    -- Replace its pending entry without showing it ahead of that group.
    if not waiting then M.onSwap({ anchorId = anchorId, add = { key } }) end
    return
  end
  local hit = false
  for _, inst in ipairs({ live[key] or false, pending[key] or false }) do
    if inst and not inst.doomed and inst.material then
      if not satmat.isNewer(tex, inst.texture) then inst.texture = tex end -- never back to an older revision
      satmat.requestRetex(inst.material, tex)
      hit = true
    end
  end
  if not hit then counters.retexStale = counters.retexStale + 1 end
end

------------------------------------------------------------------------------------------
-- terrain block

-- info: the block's terrain message (or nil): zBase, the floor no sample of the block lies under, and `cover`, the
-- server's exact sinks of the partial tiles against this block's heights ({key = m}).
local function setBlock(cx, cy, info)
  local x0, y0, x1, y1 = lattice.coverBox(cx, cy)
  local fl = type(info) == 'table' and tonumber(info.zBase) or nil
  local cv = type(info) == 'table' and type(info.cover) == 'table' and info.cover or nil
  block = { cx = cx, cy = cy, x0 = x0, y0 = y0, x1 = x1, y1 = y1, floor = fl, cover = cv }
end

-- Near visual from the server's hello: 'mesh' (tiles are the whole visible ground, the block is
-- physics-only) or 'terrain' (v1.2). A change re-applies every shown tile's cover state at once
-- (mesh: covered tiles come back at their true height).
function M.setNearVisual(mode)
  mode = (mode == 'mesh' or mode == 'detail') and mode or 'terrain'
  if mode == nearVisual then return end
  nearVisual = mode
  for _, inst in pairs(live) do applyCover(inst, false) end
  for _, inst in pairs(old) do applyCover(inst, false) end
end

function M.nearVisual() return nearVisual end

-- Detail mode, dev tools (raw / generated before-after captures): on = the tiles are the ground again
-- (nothing covered; core hides the block), off = the block. Re-applies every tile's cover at once.
function M.setRawView(on)
  on = on and true or false
  if on == rawView then return rawView end
  rawView = on
  for _, inst in pairs(live) do applyCover(inst, false) end
  for _, inst in pairs(old) do applyCover(inst, false) end
  return rawView
end

function M.rawView() return rawView end

-- The terrain block moved or was replaced in place (terrain-follow commit frame, after importMaps + setPosition; a
-- graded block in place of its provisional one). Covers and uncovers far tiles, each against this block (info: its
-- terrain message, setBlock); about 48 setPosition/setHidden calls for a 256 m move. Returns the changes.
function M.onBlockCommit(cx, cy, info)
  setBlock(cx, cy, info)
  local n = 0
  for _, inst in pairs(live) do if applyCover(inst, true) then n = n + 1 end end
  for _, inst in pairs(old) do if applyCover(inst, true) then n = n + 1 end end
  return n
end

-- Is every 256 m cell that a move of the block from (ocx, ocy) to (ncx, ncy) uncovers shown by a
-- loaded tile? (commit gating, design 2.3; the server streams these first.) Also false while a
-- coarser-than-L0 tile overlaps the new block: the server forces L0 under the pending block, and
-- until that split has run here, a coarse tile across the block's edge would stay shown at its
-- true height over the new terrain (coverOf only covers tiles fully inside the block), and one
-- inside it would be hidden (it has no `sink`), leaving the 2 m N/E strip uncovered.
function M.uncoverReady(ocx, ocy, ncx, ncy)
  if not blockShown() then return true end -- the block is invisible: a move uncovers nothing
  local ox0, oy0, ox1, oy1 = lattice.coverBox(ocx, ocy)
  local nx0, ny0, nx1, ny1 = lattice.coverBox(ncx, ncy)
  local fl = forcedLevel()
  local L = lattice.L0 * 2 ^ fl
  local e = 0.01
  for _, inst in pairs(live) do
    if not inst.failed and inst.x0 < nx1 - e and nx0 + e < inst.x1 and inst.y0 < ny1 - e and ny0 + e < inst.y1
      and (inst.level > fl or inst.x0 < nx0 - e or inst.y0 < ny0 - e or inst.x1 > nx1 + e or inst.y1 > ny1 + e) then
      return false
    end
  end
  local idx = {}
  for _, inst in pairs(live) do
    if inst.level == fl and not inst.failed then idx[floor(inst.x0 / L + 0.5) .. ',' .. floor(inst.y0 / L + 0.5)] = true end
  end
  local function anyCovers(px, py, set)
    for _, inst in pairs(set) do
      if not inst.failed and not inst.doomed and px > inst.x0 and px < inst.x1 and py > inst.y0 and py < inst.y1 then
        return true
      end
    end
    return false
  end
  for gx = ox0, ox1 - 1, L do
    for gy = oy0, oy1 - 1, L do
      local px, py = gx + L / 2, gy + L / 2
      if not (px > nx0 and px < nx1 and py > ny0 and py < ny1)
        and not idx[floor(gx / L + 0.5) .. ',' .. floor(gy / L + 0.5)]
        and not anyCovers(px, py, live) and not anyCovers(px, py, old) then
        return false
      end
    end
  end
  return true
end

------------------------------------------------------------------------------------------
-- anchors

local function setTransform(inst)
  local o = getObj(inst)
  if o then o:setPosRot(inst.x, inst.y, inst.z + inst.off, inst.qx, inst.qy, inst.qz, inst.qw) end
end

-- Origin rebase: map every tile into the new frame, T_new = R*T_old + t (xf from
-- geodesy Anchor:transformTo). TSStatic:setPosRot(x,y,z, qx,qy,qz,qw) takes a BeamNG quaternion
-- (editor/tech/roadArchitect/staticMesh.lua:151, tech/techCore.lua handleTeleportScenarioObject).
-- The tile's own rotation is applied first, then R: q_new = q_old * Rq (BeamNG order).
-- Running transitions end first. Call before switchAnchor(..., true). newAnchor (geodesy): the new anchor, into whose
-- world the global tiles are placed exactly (their own placement, not the move).
function M.transform(xf, newAnchor)
  finishAll()
  dropAllSpares() -- their positions are the old frame's
  if xf.inverse then
    local inv = xf:inverse()
    for _, f in ipairs(oldFrames) do table.insert(f.invs, 1, inv) end
    table.insert(oldFrames, 1, { anchor = anchorId, session = session, invs = { inv } })
    oldFrames[5] = nil -- a tile older than four rebases is long gone
  end
  local bx, by, bz, bw = xf:beamngQuat()
  local function move(inst)
    if inst.doomed then return end
    if inst.global and newAnchor then
      placeGlobal(inst, newAnchor)
      setTransform(inst)
      return
    end
    local sx, sy = inst.x1 - inst.x0, inst.y1 - inst.y0
    -- footprint: AABB of the moved corners (slightly larger than the turned box; a piece's box is not square)
    local ax, ay = xf:apply(inst.x0, inst.y0, inst.z)
    local bx_, by_ = xf:apply(inst.x0 + sx, inst.y0, inst.z)
    local cx, cy = xf:apply(inst.x0, inst.y0 + sy, inst.z)
    local dx, dy = xf:apply(inst.x0 + sx, inst.y0 + sy, inst.z)
    inst.x0, inst.y0 = min(ax, bx_, cx, dx), min(ay, by_, cy, dy)
    inst.x1, inst.y1 = max(ax, bx_, cx, dx), max(ay, by_, cy, dy)
    inst.x, inst.y, inst.z = xf:apply(inst.x, inst.y, inst.z)
    inst.qx, inst.qy, inst.qz, inst.qw = geodesy.quatMul(inst.qx, inst.qy, inst.qz, inst.qw, bx, by, bz, bw)
    inst.rotated = true
    setTransform(inst)
  end
  for _, inst in pairs(live) do move(inst) end
  for _, inst in pairs(old) do move(inst) end
  epoch, oldList, passAt = epoch + 1, nil, nil -- (the old boxes moved: no tile's sweep memo holds)
  if newAnchor then anchorObj = newAnchor end
  if watcher then watcher.onReset() end
end

-- The current anchor (geodesy) the global tiles are placed into; a change places every kept one again.
function M.setAnchor(a)
  if a == anchorObj then return end
  anchorObj = a
  if not a then return end
  for _, set in ipairs({ live, pending }) do
    for _, inst in pairs(set) do
      if inst.global and not inst.doomed then
        placeGlobal(inst, a)
        if inst.id then setTransform(inst) end
      end
    end
  end
end

function M.anchorObj() return anchorObj end

-- New committed anchor. keepOld=true (rebase): current tiles stay until the server removes them or
-- the new far_done. keepOld=false (teleport): everything is hidden at once and deleted progressively.
-- blk: the new anchor's terrain block {cx, cy}; the kept tiles' cover state follows it at once (false: none, nil: kept).
-- newSession: the server session the new anchor belongs to (hello.sessionId; nil = unchanged). A
-- resync with a restarted server keeps the old session's tiles like a rebase; its far_removes never
-- come (the new server does not know them), so they go when covered (mesh) or at the new far_done.
function M.switchAnchor(newAnchorId, keepOld, blk, newSession, newAnchor)
  switching = true
  local ok, err = pcall(switchAnchor, newAnchorId, keepOld, blk, newSession, newAnchor)
  switching = false
  dropAllSpares()
  if not ok then error(err, 0) end
end

-- The swaps still waiting at a switch, carried into the new anchor by their global tiles (the local ones and the pieces
-- go to `old`). The server counts an emitted swap as shown and sends it only once: a dropped one left its global add
-- hidden and its global remove drawn for good, and the orphaned add kept the old tiles from being swept. A swap whose
-- adds are all global keeps its global removes. One that also added an anchor-local tile has lost that tile's cover: its
-- global removes stay drawn as old tiles until the new anchor's far_done has covered them (stale; a teleport drops
-- them). A tile stale before an earlier waiting swap showed it is never shown, and what it was to replace is stale in
-- its place; one that a later waiting swap adds again stays. Returns the carried groups and the stale instances, taken
-- out of globals / loading.
local function carrySwaps(globals, loading)
  local kept, stale, adder, lastAdd = {}, {}, {}, {}
  for i, g in ipairs(groups) do
    if g.state == 'wait' then for _, k in ipairs(g.add) do lastAdd[k] = i end end
  end
  local function lose(key, i)
    if (lastAdd[key] or 0) > i then return end
    if globals[key] then
      stale[#stale + 1] = globals[key]
      globals[key] = nil
    end
    local c = adder[key]
    if not c then return end
    adder[key] = nil
    for n = #c.add, 1, -1 do if c.add[n] == key then table.remove(c.add, n) end end
    if loading[key] then
      doom(loading[key], true)
      loading[key] = nil
    end
    local uncovered = c.remove
    c.remove = {}
    for _, k in ipairs(uncovered) do lose(k, c.at) end
  end
  for i, g in ipairs(groups) do
    if g.state == 'wait' then
      local c = { id = g.id, add = {}, remove = {}, state = 'wait', msgIn = g.msgIn, msgOut = g.msgOut, n = g.n, at = i }
      local lost = g.retire or false -- (a late swap still waiting has lost its local adds already: globalHalf)
      for _, k in ipairs(g.add) do
        if M.parseGlobal(k) and (loading[k] or globals[k] or not goneFor(g, k)) then
          c.add[#c.add + 1] = k
          adder[k] = c
        else lost = true end
      end
      for _, k in ipairs(g.remove) do if M.parseGlobal(k) then c.remove[#c.remove + 1] = k end end
      if lost then
        local uncovered = c.remove
        c.remove = {}
        for _, k in ipairs(uncovered) do lose(k, i) end
      end
      kept[#kept + 1] = c
    end
  end
  local out = {}
  for _, c in ipairs(kept) do if #c.add > 0 or #c.remove > 0 then out[#out + 1] = c end end
  return out, stale
end

-- A previous anchor's tiles that nothing can draw any more, gone at the switch (one pass a rebase, none a frame): while
-- the imports do not keep up with a long fast drive the sweep's turn never comes, and tiles of every anchor so far were
-- kept, hundreds of km behind. Only past the engine's view distance (LevelInfo.visibleDistance, at least OLD_REACH_M)
-- plus a margin for the way the player goes round the new origin before the next move: what is dropped is not on screen.
M.OLD_REACH_M = 100000        -- (core.lua VISIBLE_DISTANCE)
M.OLD_REACH_MARGIN_M = 20000  -- (over rebase.MAX_DISTANCE)
local function dropOldOutOfReach()
  local li = scenetree.theLevelInfo
  local reach = max(li and tonumber(li.visibleDistance) or huge, M.OLD_REACH_M) + M.OLD_REACH_MARGIN_M
  local drop = {}
  for k, o in pairs(old) do
    local dx, dy = max(o.x0, 0, -o.x1), max(o.y0, 0, -o.y1)
    if dx * dx + dy * dy > reach * reach then drop[#drop + 1] = { k = k, o = o } end
  end
  table.sort(drop, function(a, b) return a.o.seq < b.o.seq end)
  for _, d in ipairs(drop) do
    old[d.k] = nil
    oldCount = oldCount - 1
    doom(d.o, false)
  end
  counters.oldOutOfReach = (counters.oldOutOfReach or 0) + #drop
end

switchAnchor = function(newAnchorId, keepOld, blk, newSession, newAnchor)
  slowWait, rebaseFill = 0, keepOld
  finishAll()
  dropAllSpares()
  ensureMaterial()
  -- global tiles stay shown (the server keeps them, any anchor's), placed into the new anchor; another server
  -- session's are a previous anchor's tiles (that server does not know them)
  local sameSession = newSession == nil or newSession == session
  local due = minPendingSeq() -- (with the global tiles still loading: a removal after one waits for it)
  local globals, loading, carriedSwaps, stale = {}, {}, {}, {}
  if sameSession then
    for key, inst in pairs(live) do
      if inst.global and not inst.doomed then globals[key] = inst end
    end
    for key in pairs(globals) do live[key] = nil end
    -- ... and those still loading (sent, not swapped in): the server keeps them sent, its swap comes under the new
    -- anchor (sent again otherwise: a global tile in flight at a rebase was built and imported twice)
    for key, inst in pairs(pending) do
      if inst.global and not inst.doomed then loading[key] = inst end
    end
    for key in pairs(loading) do pending[key] = nil end
    if #groups > 0 then carriedSwaps, stale = carrySwaps(globals, loading) end
  end
  local keep = {}
  if keepOld then
    -- removals whose adds are all shown stay valid in the new frame
    for i = rH, rT do
      local r = removals[i]
      if r.seq < due and not r.inst.doomed then
        keep[#keep + 1] = { inst = r.inst, seq = 0, oldKey = r.oldKey or oldKey(session, anchorId, r.inst.key) }
      end
    end
    local dropped = false
    for _, inst in ipairs(bySeq(pending)) do
      if not inst.prefetch then dropped = true end
      doom(inst, true)
    end
    if dropped and anchorId ~= nil then lossy[anchorId] = true end
    for key, inst in pairs(live) do
      old[oldKey(session, anchorId, key)] = inst
      oldCount = oldCount + 1
    end
    for _, inst in ipairs(stale) do
      old[oldKey(session, anchorId, inst.key)] = inst
      oldCount = oldCount + 1
    end
    dropOldOutOfReach()
  else
    for _, inst in ipairs(stale) do doom(inst, true) end
    for _, set in ipairs({ live, old, pending }) do
      for _, inst in ipairs(bySeq(set)) do doom(inst, true) end
    end
    old, oldCount, lossy, oldFrames = {}, 0, {}, {}
  end
  pending, live = loading, globals
  pendMin = nil
  nPendMain = 0 -- (recounted: once a switch, over the carried tiles only)
  for _, inst in pairs(loading) do if not inst.prefetch then nPendMain = nPendMain + 1 end end
  if newAnchor and newAnchor ~= anchorObj then
    anchorObj = newAnchor
    for _, inst in pairs(globals) do
      placeGlobal(inst, newAnchor)
      setTransform(inst)
    end
  end
  mainQ, mH, mT, preQ, pH, pT, nQueued = {}, 1, 0, {}, 1, 0, 0
  for _, inst in ipairs(bySeq(loading)) do      -- (transform moved only the shown ones)
    placeGlobal(inst, anchorObj)
    if inst.id then setTransform(inst) end
    if inst.queued then
      nQueued = nQueued + 1
      if inst.prefetch then pT = pT + 1; preQ[pT] = inst else mT = mT + 1; mainQ[mT] = inst end
    end
  end
  for _, inst in pairs(globals) do applyCover(inst, false) end
  groups, activeGroups, moving = carriedSwaps, 0, {}
  removals, rH, rT = keep, 1, #keep
  anchorId = newAnchorId
  if newSession ~= nil and newSession ~= session then
    lossy = {} -- anchor ids of the previous session mean nothing to the new server
    session = newSession
  end
  doneReceived = false
  -- owed: a global key not withdrawn stays owed (the server keeps global tiles sent across anchors), boxed again in
  -- the new frame (everywhere without a new anchor object); local, piece and withdrawn keys go (the new anchor's
  -- far_done covers their area); another session owes nothing
  local carried = {}
  if sameSession then
    for _, e in ipairs(owedList) do -- (in owe order)
      if not e.dead and not e.withdrawn and M.parseGlobal(e.key) then carried[#carried + 1] = e.key end
    end
  end
  owed, owedList, nOwedDead, nWithdrawn, goneAt = {}, {}, 0, 0, {}
  -- (a new epoch: the carried entries are boxed again in the new frame and the old tiles moved (transform), so no memo
  -- survives; the pass, if any, starts over at the new far_done: DESIGN-COVER v3.1 section 5 / 6.7, C17e)
  epoch, oldList, passAt = epoch + 1, nil, nil
  for _, key in ipairs(carried) do owe(key, not newAnchor and { every = true } or nil) end
  sweepDirty = true
  if not keepOld then oldHeld = false end
  missingAsked, missingOut, standIns = {}, nil, {}
  -- (a carried global stand-in is NOT registered again: in the new frame the global boxes are AABBs of turned quads,
  -- their sum passes 100% of its box over a child still missing and it went with no ground there (Codex round 1 P1
  -- on slice 1, test_farfield_cover s1-p1). As on dev it then stays until a swap names its key, a teleport or another
  -- session (a leak, not a hole); dropCoveredOld counts no global tile, so it is not cover there either.)
  if blk then
    setBlock(blk.cx, blk.cy, blk)
    for _, inst in pairs(old) do applyCover(inst, false) end
  elseif blk == false then
    -- (no block in the new frame: the 3D map's view-only origin, core commitRebase 'view'; the car's block stays in
    -- its own frame, hidden: nothing is covered here)
    block = nil
    for _, inst in pairs(old) do applyCover(inst, false) end
    for _, inst in pairs(live) do applyCover(inst, false) end
  end
end

------------------------------------------------------------------------------------------
-- per frame

-- The camera-order key of a queued tile: distance squared, by its size on screen in mesh mode, outside the
-- view cone VIEW_PENALTY times as far (squared here), so what is on screen fills first (server/farfield.py
-- view_distance, the same cone).
local function pickKey(inst, cam, fx, fy, cosmax, screen, pen2, cov2)
  local dx = max(inst.x0 - cam.x, 0, cam.x - inst.x1)
  local dy = max(inst.y0 - cam.y, 0, cam.y - inst.y1)
  local d = dx * dx + dy * dy
  if screen then
    -- by its size on screen (2026-11-13): distance over edge, so the coarse tiles of the horizon come with the
    -- near ones of the same apparent size instead of after every near tile; a tile under the shown block
    -- (hidden or sunk there) after the seen ones
    local s = max(inst.x1 - inst.x0, inst.y1 - inst.y0, 1)
    d = d / (s * s)
    if d == 0 then d = 1e-6 * (s * s) / 65536 end   -- (tiles round the camera: finest first, as by distance)
    if coverOf(inst) == 'interior' then d = (d + 1) * cov2 end
  end
  if cosmax and d > 0 then
    local cx, cy = (inst.x0 + inst.x1) / 2 - cam.x, (inst.y0 + inst.y1) / 2 - cam.y
    local r = sqrt(cx * cx + cy * cy)
    if r > inst.x1 - inst.x0 and (cx * fx + cy * fy) / r < cosmax then d = d * pen2 end
  end
  return d
end

-- One camera-order scan a frame, not one per import. Within an update the camera, the shown block and the
-- queue's membership do not change (only an imported tile's own `queued` flag), so the best-first order is
-- fixed for the frame: buildPick keeps the PICK_KEEP best and each import pops the next (popPick re-checks it
-- still qualifies). The old rescan per import made a frame importing I of n queued tiles pay n*(I+1) key
-- computations - after a teleport (400+ tiles queued) into the loading cover's large budget, thousands of
-- them a frame, on top of the imports themselves. The candidate storage (pickD/pickInst) is reused across
-- scans: no tables are allocated per frame, and a blocked frame (heavy/quiet: the governor refuses every
-- unit) skips the scan entirely - the queue head is returned unranked, the caller's first try breaks.
-- PICK_KEEP 16, not 64: the insertion sort's worst case (a queue in reverse camera order) is n*(K-1) shifts a
-- scan, paid also by a frame that then imports nothing - 400 tiles: ~5.9k shifts at 16, ~23k at 64. A frame
-- importing more than 16 tiles rescans (the kept list runs out), still far below the old rescan per import.
M.PICK_KEEP = 16
local pickD, pickInst, pickN, pickPos, pickFrame = {}, {}, 0, 1, -1
local pickBuilds = 0          -- scans done (M._pickBuilds: diagnostics/tests - one per frame at most)
local pickShifts = 0          -- insertion-sort moves, all scans (M._pickShifts: tests - the cost bound)
local function buildPick(cam)
  pickN, pickPos, pickFrame = 0, 1, frameN
  pickBuilds = pickBuilds + 1
  local fx, fy = cam.fx or 0, cam.fy or 0
  local fn = sqrt(fx * fx + fy * fy)
  local cosmax
  if fn > 0.2 then
    fx, fy = fx / fn, fy / fn
    local half = deg(atan(tan(rad(cam.fovDeg or 60) / 2) * 16 / 9)) + M.VIEW_MARGIN_DEG
    cosmax = math.cos(rad(min(half, M.VIEW_MAX_DEG)))
  end
  local pen2 = M.VIEW_PENALTY * M.VIEW_PENALTY
  local cov2 = M.COVERED_PENALTY * M.COVERED_PENALTY
  local screen = M.SCREEN_ORDER and blockShown()   -- (mesh mode: the tiles are the near ground, nearest first)
  for i = mH, mT do
    local inst = mainQ[i]
    if pending[inst.key] == inst and inst.queued then
      local g = screen and inst.split
      local d
      if g and g.state == 'wait' then
        -- Include already imported siblings: they are still hidden until this split is ready.
        if g.pickFrame ~= frameN then
          g.pickFrame, g.rank = frameN, huge
          for _, k in ipairs(g.add) do
            local p = pending[k]
            if p and not p.failed then
              g.rank = min(g.rank, pickKey(p, cam, fx, fy, cosmax, screen, pen2, cov2))
            end
          end
        end
        d = g.rank
      else
        d = pickKey(inst, cam, fx, fy, cosmax, screen, pen2, cov2)
      end
      -- the PICK_KEEP smallest, ascending (ties keep the scan order, as the old rescan's `d < bd` did). Only a
      -- finite key is eligible, as in the old rescan (bd started at huge): a camera at math.huge (or NaN)
      -- selects nothing rather than importing in scan order
      if d < huge and (pickN < M.PICK_KEEP or d < pickD[pickN]) then
        if pickN < M.PICK_KEEP then pickN = pickN + 1 end
        local p = pickN
        while p > 1 and pickD[p - 1] > d do
          pickD[p], pickInst[p] = pickD[p - 1], pickInst[p - 1]
          p = p - 1
        end
        pickShifts = pickShifts + (pickN - p)
        pickD[p], pickInst[p] = d, inst
      end
    end
  end
end

function M._pickBuilds() return pickBuilds end
function M._pickShifts() return pickShifts end

local function popPick()
  while pickPos <= pickN do
    local inst = pickInst[pickPos]
    -- (the cursor stays on a tile until its spawn attempt clears queued: after its material step a
    -- still-queued tile is the next candidate again, so a farther tile cannot take the mesh slot over it)
    if pending[inst.key] == inst and inst.queued then return inst end
    pickPos = pickPos + 1
  end
  return nil
end

-- The next tile to import: group tiles in the server's order, then prefetch tiles. Mesh mode
-- (cam given): the queued group tile nearest the camera instead. The near ground IS these tiles
-- there, and after a rebase (or a teleport) hundreds of tiles queue up faster than the budget
-- imports them (~0.7 textured tiles per frame): in server order the ground the car drives onto
-- would wait behind distant tiles for seconds (the old anchor's or a coarser tile showing
-- meanwhile). Terrain mode keeps the server's order (v1.2).
local function peekImport(cam, gov)
  while mH <= mT do
    local inst = mainQ[mH]
    if pending[inst.key] == inst and inst.queued then break end
    mainQ[mH] = nil
    mH = mH + 1
  end
  if mH <= mT then
    if not meshLayout() or not cam then return mainQ[mH], true end
    -- (a blocked frame (heavy/quiet) refuses every unit: return the head unranked, skip the ranked scan)
    if gov and (gov.blocked or (gov.isHeavyFrame and gov:isHeavyFrame())) then return mainQ[mH], true end
    if pickFrame ~= frameN then buildPick(cam) end
    local inst = popPick()
    if not inst and pickN > 0 then     -- the kept list ran out mid-frame: scan again for the rest
      buildPick(cam)
      inst = popPick()
    end
    return inst, true
  end
  while pH <= pT do
    local inst = preQ[pH]
    if pending[inst.key] == inst and inst.queued then return inst, false end
    preQ[pH] = nil
    pH = pH + 1
  end
end

local function hasWaitingGroups()
  for _, g in ipairs(groups) do if g.state == 'wait' then return true end end
  return false
end

-- Group tiles wait to be imported (the governor's lanes: core sets gov.farWait from it each frame). Prefetch tiles do
-- not count: they load only when nothing else waits.
function M.importWaiting()
  for i = mH, mT do
    local inst = mainQ[i]
    if inst and pending[inst.key] == inst and inst.queued then return true end
  end
  return false
end

-- Streaming work waiting (for the governor's budget ramp).
function M.hasWork()
  return nQueued > 0 or #doomed > 0 or rH <= rT or hasWaitingGroups() or satmat.hasDeletes() or satmat.hasRetex()
end

-- The main (not prefetch) tiles in `pending`: the counter (no walk). walkPendingMain: the same by a full walk (the
-- sweep's confirmation, tests).
local function pendingMainCount() return nPendMain end
local function walkPendingMain()
  local n = 0
  for _, inst in pairs(pending) do if not inst.prefetch then n = n + 1 end end
  return n
end
local driftLogged = false
-- The sweep may run (the counter says 0): one walk confirms it, at most once a sweep. A mismatch (a write of `pending`
-- that missed the counter) logs once, takes the walk's count and holds the sweep (a false 0 would sweep early).
local function pendingMainConfirmed()
  local n = walkPendingMain()
  if n == nPendMain then return true end
  if not driftLogged then
    driftLogged = true
    log('W', 'beamngEarth', string.format('far pending counter drift: %d counted, %d pending (resynced)', nPendMain, n))
  end
  counters.pendDrift = (counters.pendDrift or 0) + 1
  nPendMain = n
  return n == 0
end

-- The shown tile containing (x, y) in `set` (live, or old with anchor a: keys 'a/L_i_j'), finest
-- level first, from the exact level up: at most MAX_LEVEL - exactLevel + 1 table lookups.
-- (the live set's key of each level kept while the player stays in its cell: no number formatting a frame for the
-- exactMiss metric, tq263. Cells 0 are not kept: floor can give -0, which formats as '-0' but compares equal to 0.)
local liveKeys = {}            -- level -> { ix, iy, key }
local function shownAt(set, sess, a, x, y)
  for l = exactLevel, M.MAX_LEVEL do
    local s = lattice.L0 * 2 ^ l
    local ix, iy = floor(x / s), floor(y / s)
    local k
    local c = a == nil and ix ~= 0 and iy ~= 0 and liveKeys[l]
    if c and c[1] == ix and c[2] == iy then
      k = c[3]
    else
      k = l .. '_' .. ix .. '_' .. iy
      if a == nil and ix ~= 0 and iy ~= 0 then
        local e = liveKeys[l]
        if e then e[1], e[2], e[3] = ix, iy, k else liveKeys[l] = { ix, iy, k } end
      end
    end
    local inst = set[a ~= nil and oldKey(sess, a, k) or k]
    if inst and inst.shown and not inst.failed and not inst.doomed then return inst end
  end
end

-- The ground under the player this frame (after this frame's reveals): see the module header.
local function updateUnder(player)
  local px, py, pz = tonumber(player.x), tonumber(player.y), tonumber(player.z) or 0
  if not px or not py or anchorId == nil then return end
  local inst, isOld = shownAt(live, nil, nil, px, py), false
  if not inst then
    for _, f in ipairs(oldFrames) do
      local x, y, z = px, py, pz
      for _, inv in ipairs(f.invs) do x, y, z = inv:apply(x, y, z) end
      inst = shownAt(old, f.session, f.anchor, x, y)
      if inst then isOld = true; break end
    end
  end
  local miss = false
  if meshLayout() and not blockShown() then -- else the TerrainBlock itself is the visible near ground
    miss = not inst or inst.level ~= exactLevel or abs(inst.off) > M.EXACT_OFF
    counters.exactFrames = counters.exactFrames + 1
    if miss then counters.exactMiss = counters.exactMiss + 1 end
  end
  under.level, under.old, under.miss = inst and inst.level, isOld, miss
end

-- gov: governor instance (governor.lua); dt: s since the last frame (wall); cam: nil or
-- {x,y,z,fx,fy,fz,fovDeg} for the off-screen test; player: nil or {x,y,z} (the exactMiss metric).
-- A single unit (a swap group's start, a spawn, a material, a removal) this slow is logged, a few per session: the
-- governor charges a unit after it ran, so one can take a whole frame ("far 78.9" ms in one hitch of a 150 mph NYC
-- drive, 2026-11-05, with nothing saying which)
M.SLOW_UNIT_MS = 30
M.SLOW_UNIT_LOGS = 20
M.SLOW_UNIT_ALWAYS_MS = 500   -- ... but one this slow is always logged (a 5.3 s createObject, 2026-11-28)
-- createObject / material creation are synchronous and engine-side, sometimes 30-210 ms (once 5.3 s); the governor
-- charges an import after it runs. Space out further imports unless a cover or rebase needs the tile.
M.SLOW_WAIT_MS = 50
M.SLOW_WAIT_FRAMES = 4   -- (3 frames skipped)
local slowLogged = 0
local slowLast = nil
local function slowUnit(kind, ms, what)
  if ms >= M.SLOW_WAIT_MS and (kind == 'spawn' or kind == 'material') then slowWait = M.SLOW_WAIT_FRAMES end
  if ms < M.SLOW_UNIT_MS then return end
  counters.slowUnits = (counters.slowUnits or 0) + 1
  slowLast = string.format('far %s %.0f ms: %s', kind, ms, what)
  if slowLogged >= M.SLOW_UNIT_LOGS and ms < M.SLOW_UNIT_ALWAYS_MS then return end
  slowLogged = slowLogged + 1
  log('W', 'beamngEarth', string.format('far field: one %s took %.1f ms (%s)', kind, ms, what))
end
-- The last slow unit since the previous call (nil: none), for the perf hitch line (core noteHitch).
function M.takeSlowUnit() local s = slowLast; slowLast = nil; return s end

local function notePair(o, i) -- (tests only: trackPairs)
  if pairEpoch ~= epoch then pairT, pairMax, pairEpoch = {}, 0, epoch end
  local t = pairT[o]
  if not t then t = {}; pairT[o] = t end
  t[i] = (t[i] or 0) + 1
  if t[i] > pairMax then pairMax = t[i] end
end
-- Old tile o under an owed box (true), under none (false), or the frame's sweepBudget spent first (nil: the scan goes
-- on from o's memo at the next call; never with free: step 3's scan, outside the budget, always answers). The memo, per
-- tile and epoch (o.hep): o.hk the entry holding it (o.hg its box generation), o.hi the last owedList index tested or
-- skipped. An alive holder with the same box answers with no test; a dead holder sends the scan on from its index + 1,
-- a narrowed one (owe()) tests it again first. owedList is append only, so every entry o has not tested lies above
-- o.hi: a pair is tested at most once an epoch (a narrowing re-tests its holders), none is skipped. Each index visited
-- costs 1 of sweepBudget, a dead entry too (Codex v3 P2: the partial-scan transition: hi advances within one tile);
-- each alive entry visited is a box test (sweepBoxTests).
local function held(o, free)
  if budgetAt ~= frameN then budgetAt, sweepBudget = frameN, M.SWEEP_TESTS_FRAME end
  if o.hep ~= epoch then o.hep, o.hk, o.hg, o.hi = epoch, nil, nil, 0 end
  local h = o.hk
  if h then
    if not h.dead then
      if o.hg == h.gen then return true end
      o.hi = h.idx - 1
    end
    o.hk = nil
  end
  local i, n, tests, res = o.hi, #owedList, 0, false
  while i < n do
    if not free then
      if sweepBudget <= 0 then res = nil; break end
      sweepBudget = sweepBudget - 1
    end
    i = i + 1
    local e = owedList[i]
    if not e.dead then
      tests = tests + 1
      if trackPairs then notePair(o, i) end
      if e.every or (o.x0 < e[3] and e[1] < o.x1 and o.y0 < e[4] and e[2] < o.y1) then
        o.hk, o.hg, res = e, e.gen, true
        break
      end
    end
  end
  o.hi = i
  counters.sweepBoxTests = (counters.sweepBoxTests or 0) + tests
  return res
end
-- Step 3: the far_remove r of an old tile under an owed box is consumed and the tile kept (true), else false. Never
-- deferred: its scan (at most one walk of owedList from the tile's memo, as slice 4's one walk) is outside the pass's
-- budget, so every due removal is decided in its frame, while the box that holds it is owed (Codex 6c round 1 P1: a
-- deferred removal kept its fence and ran after the box was gone: test_farfield_sliced C17g, C17h). Asked only once
-- the governor allows the reveal (a blocked frame tests no box).
local function owedHolds(r)
  if not (r.oldKey and next(owed) ~= nil and old[r.oldKey] == r.inst) then return false end
  if not held(r.inst, true) then return false end
  counters.owedHeld = (counters.owedHeld or 0) + 1
  oldHeld = true
  return true
end
-- The sweep (step 5): nothing owed, every old tile goes (dev's sweep, one frame). Else a pass over oldList in seq
-- order, sliced: each frame goes on from the cursor until sweepBudget is spent (a tile's visit costs 1, held() its
-- tests and skips; a scan cut short resumes there next frame). A tile no owed box holds goes, the rest stay. Tiles
-- before the cursor are decided, those after it untouched (in `old`, drawn); each decision used the owed set of its own
-- frame, as an unsliced pass in that frame would. An owed write during a pass sets sweepDirty: one more pass after it
-- (visits, plus the re-scans of tiles whose holder died). A switch restarts the pass (switchAnchor: a new epoch).
local function sweep()
  if next(owed) == nil then
    for _, inst in pairs(old) do doom(inst, false) end
    old, oldCount, oldFrames = {}, 0, {}
    oldHeld = false
    oldList, passAt = nil, nil
    rebaseFill, sweepDirty = false, false
    return
  end
  if not passAt then
    if not oldList then
      oldList = {}
      for k, o in pairs(old) do oldList[#oldList + 1] = { k = k, o = o } end
      table.sort(oldList, function(a, b) return a.o.seq < b.o.seq end)
    end
    passAt, passVisited, passKept = 1, nil, 0
    rebaseFill, sweepDirty = false, false
  end
  if budgetAt ~= frameN then budgetAt, sweepBudget = frameN, M.SWEEP_TESTS_FRAME end
  local list = oldList
  while passAt <= #list do
    if passVisited ~= passAt then
      if sweepBudget <= 0 then return end
      sweepBudget = sweepBudget - 1
      passVisited = passAt
    end
    local d = list[passAt]
    local o = d.o
    if old[d.k] == o and not o.doomed then
      local h = held(o)
      if h == nil then return end -- (the budget is spent: the cursor waits on this tile)
      if h then
        passKept = passKept + 1
      else
        old[d.k] = nil
        oldCount = oldCount - 1
        doom(o, false)
      end
    end
    passAt = passAt + 1
  end
  local kept = {} -- (the pass ends: the next one walks only what is left)
  for _, d in ipairs(list) do if old[d.k] == d.o and not d.o.doomed then kept[#kept + 1] = d end end
  oldList, passAt = kept, nil
  oldHeld = oldCount > 0
  if not oldHeld then oldFrames, oldList = {}, nil end
  counters.sweepPartial = (counters.sweepPartial or 0) + 1
  counters.sweepHeld = (counters.sweepHeld or 0) + passKept
end
-- Step 5's gate (a function: M.update is at the upvalue limit). The owed-only pass is sliced (sweep): once begun it
-- goes on (passAt) while the other terms hold, else its cursor waits; the walk confirming the pending counter runs at
-- a pass's first frame only.
local function sweepFrame()
  if (rebaseFill or passAt or (oldHeld and sweepDirty)) and doneReceived and #groups == 0 and pendingMainCount() == 0
      and (passAt or pendingMainConfirmed()) then
    sweep()
  end
end

function M.update(gov, dt, cam, player, urgentImports)
  clock = clock + min(max(dt or 0, 0), M.MAX_DT)
  frameN = frameN + 1
  local now = gov.clock
  local units = 0
  if traceBase then traceBaseline(gov) end

  -- 1. motion: finish crossovers that are over, then move what moves (time based, always runs)
  local t0 = now()
  local nMoving = 0
  for _, g in ipairs(groups) do
    if g.state == 'run' and clock - g.t0 >= g.dur then finishGroup(g) end
  end
  for inst in pairs(moving) do
    refresh(inst)
    nMoving = nMoving + 1
    if not inst.grp and not inst.coverAnim then moving[inst] = nil end
  end
  gov:chargeMotion(now() - t0)

  -- 2. start swap groups whose adds are all loaded, in order; groups sharing a key wait for the
  --    earlier one to finish
  -- (no swap group, the usual steady state: no busy / kept tables made a frame, tq263)
  local busy = #groups > 0 and {} or nil
  for _, g in ipairs(groups) do
    if g.state == 'run' then
      for _, k in ipairs(g.add) do busy[k] = true end
      for _, k in ipairs(g.remove) do busy[k] = true end
    end
  end
  local stop = false
  if preview.on then previewPending() end
  if #groups > 0 then busy = busy or {} end
  for _, g in ipairs(groups) do
    if g.state == 'wait' and preview.on then previewGroup(g) end
    if g.state == 'wait' then
      local blocked = stop or frozen
      if not blocked then
        for _, k in ipairs(g.add) do if busy[k] then blocked = true; break end end
      end
      if not blocked then
        for _, k in ipairs(g.remove) do if busy[k] then blocked = true; break end end
      end
      if not blocked and groupReady(g) then
        if gov:try('reveal') then
          local t1 = now()
          if startGroup(g, cam) then
            local ms = now() - t1
            gov:charge('reveal', ms)
            slowUnit('swap group start', ms, string.format('group %s: %d adds, %d removes', tostring(g.id), #g.add, #g.remove))
            units = units + 1
          end -- else: waits for a crossover slot; its keys stay busy, other groups go on
        else
          stop = true -- out of budget: keep the order, try again next frame
        end
      elseif traceTail and not blocked then traceGroup(g)
      end
      if g.state ~= 'done' then
        for _, k in ipairs(g.add) do busy[k] = true end
        for _, k in ipairs(g.remove) do busy[k] = true end
      end
    end
  end
  if #groups > 0 then
    local kept = {}
    for _, g in ipairs(groups) do if g.state ~= 'done' then kept[#kept + 1] = g end end
    groups = kept
  end

  -- 3. far_removes whose earlier adds are all shown (an entry whose tile is already doomed pops whatever is pending).
  --    An old tile under an owed box stays: the entry is consumed, the tile kept in `old` (`removing` stays set, a
  --    second far_remove is refused) until a sweep pass frees it (its key shown, removed or withdrawn).
  if rH <= rT then
    local due = minPendingSeq()
    while rH <= rT and (removals[rH].seq < due or removals[rH].inst.doomed) do
      local r = removals[rH]
      local h = false
      if r.inst.doomed then -- (nothing to do)
      elseif not gov:try('reveal') then break -- (before the owed boxes: a blocked frame tests none)
      else h = owedHolds(r) end
      if h or r.inst.doomed then -- (kept: the reveal granted goes unused)
      else
        local t1 = now()
        if r.oldKey then
          if old[r.oldKey] == r.inst then old[r.oldKey] = nil; oldCount = oldCount - 1 end
        elseif live[r.inst.key] == r.inst then
          live[r.inst.key] = nil
        end
        doom(r.inst, true)
        local ms = now() - t1
        gov:charge('reveal', ms)
        slowUnit('removal', ms, tostring(r.inst.key))
        units = units + 1
      end
      removals[rH] = nil
      rH = rH + 1
    end
    if rH > rT then removals, rH, rT = {}, 1, 0 end
  end

  -- 4. imports (hidden), group tiles first, prefetch only when nothing else waits. A tile with its
  --    own imagery material gets the Material first, as a separate unit (satmat.lua); a re-sent key
  --    or a sibling sharing the name re-uses it for free.
  local imported = false
  if slowWait > 0 then slowWait = slowWait - 1 end
  while slowWait == 0 or urgentImports or rebaseFill do
    -- (a blocked frame (heavy/quiet) refuses every unit: leave the loop before the material step - its
    -- satmat.ref runs without a try when the material already exists)
    if gov and (gov.blocked or (gov.isHeavyFrame and gov:isHeavyFrame())) then break end
    local inst, main = peekImport(cam, gov)
    if not inst or (slowWait > 0 and not main) then break end
    if inst.material and not inst.mat and not inst.matFailed then
      if not satmat.exists(inst.material) then
        if not gov:try('material', 'far') then break end
        local t1 = now()
        local ok, err = pcall(satmat.create, inst.material, inst.texture, inst.detail)
        if not ok then log('E', 'beamngEarth', 'far tile material failed: ' .. tostring(err)) end
        local ms = now() - t1
        gov:charge('material', ms, 'far')
        slowUnit('material', ms, tostring(inst.material))
        units = units + 1
        if satmat.exists(inst.material) then counters.materials = counters.materials + 1 end
      end
      if satmat.ref(inst.material, inst.texture) then
        inst.mat = inst.material
      else
        inst.matFailed = true -- spawn anyway: better a tile without imagery than a hole
      end
    else
      local kind = kindOf(inst)
      if not gov:try(kind, 'far') then
        if traceTail then traceRefused(gov) end
        break
      end
      local t1 = now()
      local ok, err = pcall(spawn, inst)
      if not ok then
        inst.failed = true
        log('E', 'beamngEarth', 'far tile spawn failed: ' .. tostring(err))
      end
      if inst.failed then
        counters.failed = counters.failed + 1
        releaseMat(inst)
      end
      inst.queued = false
      nQueued = nQueued - 1
      inst.importMs = now() - t1 -- shown by the dev tools' mini-map
      gov:charge(kind, inst.importMs, 'far')
      slowUnit('spawn', inst.importMs, string.format('%s %s, material %s', kind, tostring(inst.key), tostring(inst.mat or inst.material)))
      units = units + 1
      imported = true
    end
  end

  -- 4b. far_retex: material texture switches, a few per frame within the budget (never thrown out of
  --     the frame: a failing switch is counted and dropped)
  local nRetex = 0
  while nRetex < M.RETEX_PER_FRAME and satmat.hasRetex() and gov:try('retex') do
    local t1 = now()
    local ok, res = pcall(satmat.retexNext)
    if not ok then
      counters.retexFailed = counters.retexFailed + 1
      if counters.retexFailed <= 3 then log('E', 'beamngEarth', 'far tile retexture failed: ' .. tostring(res)) end
    elseif res then
      counters.retex = counters.retex + 1
    end
    gov:charge('retex', now() - t1)
    units = units + 1
    nRetex = nRetex + 1
  end

  -- 5. after a rebase: once far_done came and everything received is shown, the previous anchor's
  --    tiles go (progressively, through the delete queue)
  --    An owed key's box holds the old tiles under it (sweep); with nothing owed, all go. Again once something
  --    changed (sweepDirty) while some are held (oldHeld): the gate's booleans are an idle frame's whole cost.
  --    The owed-only pass is sliced over frames (sweepFrame, sweep).
  sweepFrame()

  -- 6. deletes; then the materials no object uses any more (never before their last object).
  --    Not in a frame that imported a tile (unless under pressure): a textured import (~3 ms) plus
  --    its material and a few deletes would make a frame more than 4 ms long.
  -- spares past SPARE_S, or beyond SPARE_MAX, join the delete queue
  while sH <= sT do
    local k = spareQ[sH]
    local sp = spares[k]
    if sp and nSpares <= M.SPARE_MAX and clock - sp.t < M.SPARE_S then break end
    spareQ[sH] = nil; sH = sH + 1
    if sp then dropSpare(k) end
  end
  if (nQueued == 0 and not imported) or #doomed > M.DELETE_PRESSURE then
    while #doomed > 0 and gov:try('delete') do
      local t1 = now()
      local id = table.remove(doomed)
      deleteById(id)
      doomedAnchor[id], doomedSession[id], doomedFolder[id] = nil, nil, nil
      local mat = matOf[id]
      if mat then
        matOf[id] = nil
        satmat.unref(mat)
      end
      gov:charge('delete', now() - t1)
      units = units + 1
    end
    while satmat.hasDeletes() and gov:try('matDelete') do
      local t1 = now()
      satmat.deleteNext()
      gov:charge('matDelete', now() - t1)
      units = units + 1
    end
  end
  lastFrame.units, lastFrame.moving = units, nMoving
  if player then updateUnder(player) end
end

-- The tile level under the player at the last update (nil: none), whether it is a previous
-- anchor's tile, and whether that frame was an exact miss (mesh mode).
function M.exactState() return under.level, under.old, under.miss end

-- The exact level of a tile grid: the level whose tile is `cells` squares of the far field's own 2 m lattice wide
-- (lattice.FAR_SQUARE, every second sample of the 1 m physics block; 32 cells: L-2 = 64 m; 64 cells: L-1 = 128 m).
function M.exactLevelFor(cells)
  cells = tonumber(cells) or 32
  return floor(ln(cells * lattice.FAR_SQUARE / lattice.L0) / ln(2) + 0.5)
end

-- The exact (physics lattice) level: -2 for the v1.3.1 32-cell layout (default), -1 for 64 cells (M1).
function M.setExactLevel(level)
  exactLevel = tonumber(level) or M.EXACT_LEVEL
  return exactLevel
end

-- Delete everything right away (extension unload / level end).
function M.clear()
  finishAll() -- tiles sinking in a crossover are in no set but the delete queue afterwards
  for _, set in ipairs({ live, old, pending }) do
    for _, inst in pairs(set) do if inst.id then deleteById(inst.id) end end
  end
  for _, id in ipairs(doomed) do deleteById(id) end
  for _, sp in pairs(spares) do deleteById(sp.id) end
  M.forget() -- deletes the per-tile materials, now that no tile uses them
end

-- forget's reset of the owe-order list and the sliced pass (a new epoch); its own function so M.forget stays under
-- LuaJIT's 60-upvalue limit (6c's epoch, oldList, passAt and budgetAt took it over).
local function forgetSweepPass()
  owedList, nOwedDead, epoch = {}, 0, epoch + 1
  oldList, passAt, budgetAt = nil, nil, nil
end

-- Forget object ids without touching the scene (the level already deleted them). Per-tile
-- materials are not level objects: they are deleted here (no tile uses them any more).
function M.forget()
  for id in pairs(objSlot) do -- their objects went with the level
    local o = objSlot[id]
    slotsGone[#slotsGone + 1] = { o.n, o.serial, o.session }
  end
  for _, set in ipairs({ pending, live, old }) do
    for _, inst in pairs(set) do if not inst.id then instGone(inst) end end
  end
  objSlot = {}
  pending, live, old, oldCount, lossy, doomed, moving = {}, {}, {}, 0, {}, {}, {}
  nPendMain, pendMin = 0, nil
  oldFrames, under.level, under.old, under.miss = {}, nil, false, false
  anchorObj = nil
  mainQ, mH, mT, preQ, pH, pT, nQueued = {}, 1, 0, {}, 1, 0, 0
  groups, activeGroups, removals, rH, rT = {}, 0, {}, 1, 0
  anchorId, doneReceived, block, session = nil, false, nil, nil
  slowWait, rebaseFill = 0, false
  missingAsked, missingOut, standIns = {}, nil, {}
  owed, nWithdrawn, oldHeld, sweepDirty, goneAt = {}, 0, false, false, {}
  forgetSweepPass()
  matOf, doomedAnchor, doomedSession, doomedFolder = {}, {}, {}, {}
  spares, spareQ, sH, sT, nSpares = {}, {}, 1, 0, 0
  slotHolder, holderPath = {}, {}
  satmat.clearAll()
  materialChecked = false
  if watcher then watcher.onReset() end
end

-- Previous anchors whose tile objects still exist here (shown as old tiles, or waiting in the
-- delete queue), sorted. Sent in every pose: the server keeps those anchors' shape and texture
-- files until they are gone. A file deleted under a live TSStatic makes the engine's file watcher
-- reload it ("Could not open '...far_<a>_....cdae'", seen in-game after a rebase whose reload
-- outlasted the server's fixed 30 s prune delay).
-- Only the current session's anchors: another session's numbers would name the new server's anchors.
function M.heldAnchors()
  local set = {}
  for _, inst in pairs(old) do
    if inst.anchor ~= nil and inst.anchor ~= anchorId and inst.anchor ~= M.GLOBAL_AID and inst.session == session then
      set[inst.anchor] = true
    end
  end
  for id, a in pairs(doomedAnchor) do
    if a ~= anchorId and a ~= M.GLOBAL_AID and (doomedSession[id] or nil) == session then set[a] = true end
  end
  local out = {}
  for a in pairs(set) do out[#out + 1] = a end
  table.sort(out)
  return out
end

-- Session folders whose files objects here still use, sorted: the shapes of every tile object
-- (shown, kept, loaded hidden or waiting for deletion) and the textures of the imagery materials
-- (satmat, until each is deleted). Sent in hello and every pose (docs/ROADMAP.md "Robustness" 3): a
-- restarted server keeps these folders, and deletes one once no pose names it any more.
function M.heldSessions()
  local set = {}
  for _, tbl in ipairs({ pending, live, old }) do
    for _, inst in pairs(tbl) do
      local f = inst.id and inst.shape and folderOfMemo(inst.shape)
      if f then set[f] = true end
    end
  end
  for _, f in pairs(doomedFolder) do if f then set[f] = true end end
  for _, sp in pairs(spares) do if sp.folder then set[sp.folder] = true end end
  satmat.eachTexture(function(tex)
    local f = tex and folderOfMemo(tex)
    if f then set[f] = true end
  end)
  local out = {}
  for f in pairs(set) do out[#out + 1] = f end
  table.sort(out)
  return out
end

-- The server session of the current anchor (switchAnchor's newSession), or nil.
function M.session() return session end

-- The committed block's cover box { cx, cy, x0, y0, x1, y1 } (nil: none; mpsession's test status)
function M.coverBlock() return block end

function M.stats()
  local n, covered, hiddenLoaded, over, overLevel, partial, partialSink, partialLevel = 0, 0, 0, 0, nil, 0, 0, nil
  local b, e = blockShown() and block or nil, 0.01
  for _, inst in pairs(live) do
    n = n + 1
    if not visibleCover(inst.cover) then covered = covered + 1 end
    if inst.cover == 'partial' then
      partial = partial + 1
      partialSink = math.max(partialSink, -inst.coverOff)
      partialLevel = math.max(partialLevel or inst.level, inst.level)
    end
    -- shown at its own height across the block's ground (GitHub #46: coarse ground drawn over the near terrain)
    if b and inst.cover == 'none' and not inst.hidden and inst.x0 < b.x1 - e and b.x0 + e < inst.x1
        and inst.y0 < b.y1 - e and b.y0 + e < inst.y1 then
      over = over + 1
      overLevel = math.max(overLevel or inst.level, inst.level)
    end
  end
  for _, inst in pairs(pending) do if inst.loaded then hiddenLoaded = hiddenLoaded + 1 end end
  local waiting = 0
  for _, g in ipairs(groups) do if g.state == 'wait' then waiting = waiting + 1 end end
  return { live = n, covered = covered, preloaded = hiddenLoaded, queued = nQueued, groups = waiting,
    transitions = activeGroups, old = oldCount, deleting = #doomed, done = doneReceived, spares = nSpares,
    sweeping = passAt ~= nil, -- (an owed-only sweep pass in progress: 6c)
    imports = counters.imports, failed = counters.failed, crossovers = counters.crossovers,
    instant = counters.instant, pops = counters.pops, capWaits = counters.capWaits, frameUnits = lastFrame.units,
    moving = lastFrame.moving, materials = satmat.count(), materialsCreated = counters.materials,
    textured = counters.textured, oldCovered = counters.oldCovered, nearVisual = nearVisual, rawView = rawView,
    waitingGroups = waiting, exactLevel = exactLevel, underLevel = under.level, underOld = under.old,
    exactMiss = counters.exactMiss, exactFrames = counters.exactFrames, retex = counters.retex,
    retexStale = counters.retexStale, retexFailed = counters.retexFailed, overBlock = over, overBlockLevel = overLevel, partial = partial,
    partialSink = partialSink, partialLevel = partialLevel, partialExact = counters.partialExact,
    partialBound = counters.partialBound, stripNoTop = counters.stripNoTop }
end

------------------------------------------------------------------------------------------
-- dev tools (dev.lua): see the module header

function M.setWatcher(w) watcher = w end
function M.setFrozen(on) frozen = on and true or false; return frozen end
function M.isFrozen() return frozen end
function M.anchorId() return anchorId end
function M.counters() return counters end -- read-only
-- The import queue and whether the anchor's tile list is complete, without stats()'s walk over every tile (core's
-- hitch lines and the status bar's loading line: a frame after a hitch should not add to it).
function M.brief(withLive)
  local n
  if withLive then
    n = 0
    for _ in pairs(live) do n = n + 1 end
  end
  return { queued = nQueued, done = doneReceived, live = n }
end

-- Every tile instance with an object (pending, live and previous anchors'; not the delete queue).
function M.eachTile(fn)
  for _, set in ipairs({ pending, live, old }) do
    for _, inst in pairs(set) do if inst.id and not inst.doomed then fn(inst) end end
  end
end

-- The instances still to import, in queue order: group tiles, then prefetch tiles (peekImport
-- picks among the group tiles, nearest the camera first in mesh mode).
function M.queuedTiles()
  local main, pre = {}, {}
  for i = mH, mT do
    local inst = mainQ[i]
    if inst and pending[inst.key] == inst and inst.queued and not inst.prefetch then main[#main + 1] = inst end
  end
  for i = pH, pT do
    local inst = preQ[i]
    if inst and pending[inst.key] == inst and inst.queued and inst.prefetch then pre[#pre + 1] = inst end
  end
  return main, pre
end

-- for tests
function M._tile(key) return live[key] end
function M._pending(key) return pending[key] end
function M._pendingMain() return nPendMain, walkPendingMain() end -- (counter, full walk)
function M._pendMin() return pendMin, walkPendMin() end -- (memo, nil = to walk; full walk)
function M._rebaseFill() return rebaseFill end
function M._owed(key) return owed[key] end
function M._owedAll() return owed, nWithdrawn end
function M._owedList() return owedList end
function M._owedIndex(key) local e = owed[key]; return e and e.idx end
function M._removals() return rT - rH + 1 end -- (far_remove entries queued)
function M._sweepState() return oldHeld, sweepDirty end
function M._passState() return passAt ~= nil, passAt end -- (a pass active; its cursor)
function M._trackPairs(on) trackPairs = on and true or false end
function M._pairTests() return pairEpoch == epoch and pairMax or 0 end -- (the max tests of one pair this epoch)
function M._oldId(a, key, s) local inst = old[oldKey(s or session, a, key)]; return inst and inst.id end
function M._old(a, key, s) return old[oldKey(s or session, a, key)] end
function M._clock() return clock end

return M
