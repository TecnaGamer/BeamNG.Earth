# BeamNG.Earth Specifications

Merged reference of the v1.x design specs (kept in version order).



---

<!-- source: SPEC_V1_1.md -->

# BeamNG.Earth v1.1: decoupled terrain-follow, rare origin rebase, dynamic LOD far field

This supersedes the parts of the v1 spec it changes. Everything else there still holds
(transport, framing, VFS paths, DEM sources, PNG orientation, winding, UI basics).

## Why (user feedback on v1, 2026-10-09)
- The origin rebase came every 1.2 km. Each one caused a ~250 ms stutter, the orbit camera swung in
  front of the car and back, and FPS stayed low for a few seconds while 556 far tiles re-loaded.
- BeamNG copes fine far from the origin. **Johnson Valley's boundary walls are 12.4 km from its origin, and
  Italy's backdrop meshes reach 15.8 km** (measured from the level files). So the origin can stay put for ~10 km.

## Measurements behind the design (in-game, 2026-10-09)
| | |
|---|---|
| `importMaps` into the existing block, with material + layer map | 2048²: 150–185 ms. **1024²: ~32 ms**. 512²: ~26 ms. Then `reloadCollision`: ~7 ms. |
| Without material / layer map | Saves only ~30 ms on 2048². With materials but an empty texture-map list, `importMaps` returns false. |
| Terrain edge | A block of N samples at spacing s has ground (collision) only on **[x0, x0 + (N-2)·s]**. Beyond that, `getHeight` returns the block z and rays miss. There is no wrap. |
| TSStatic `.dae` far tile load (main thread, no caching) | 512 tris ~3 ms, **2048 tris ~7.5 ms**, 8192 tris ~26 ms. |
| Terrain edits via setHeight/updateGrid | Physics updates by itself within ≤0.5 s, no reload needed. |

## 1. Two separate mechanisms
### 1a. Terrain-follow: frequent, cheap, same anchor
- The physics/near-render TerrainBlock has **N = 1024 samples**, with `squareSize s = 2048/1022 m (≈2.00391)`, so the
  valid area is exactly **2048 m × 2048 m**: [cx-1024, cx+1024] × [cy-1024, cy+1024].
  Block position = (cx - 1024, cy - 1024, zBase). Sample (gx,gy) is at (cx-1024+gx·s, cy-1024+gy·s). The last
  sample row and column (gx or gy = 1023) are beyond the valid area; fill them by repeating the edge.
- **The block centre (cx, cy) is always a multiple of 256 m** in the current anchor's ENU plane.
- The mod requests a new terrain when the player is **> 300 m** from the block centre (Chebyshev distance).
  The target centre is snap256(player + velocity·4 s), clamped so the player stays ≥ 600 m from every edge.
  It commits when the player is **> 450 m** from the current centre, or immediately if the new one is ready by then.
  Commit = `importMaps` + `setPosition` + `be:reloadCollision()`. Vehicles, camera and far tiles are **not** moved.
  Cost is about 40 ms.
- Heights are computed exactly as in V1 (ENU of the current anchor, curvature included). The block is axis-aligned in
  the anchor frame; at 10 km from the anchor the local tilt is 0.09°, which is negligible.
- zBase/maxHeight are per terrain, as in V1. The layer map must match N = 1024 (the mod ships a 1024² layer map).

### 1b. Origin rebase: rare, default every 10 km
- Triggers when the player's horizontal distance from the anchor origin is > **REBASE_DISTANCE = 10000 m**.
  It is configurable in the UI (2–25 km) and by console (`beamngEarth_core.setRebaseDistance(m)`).
- The new anchor = the player's geodetic position. Do the transform exactly in Lua doubles: R, t with
  p_new = R·p_old + t (old ENU → ECEF → new ENU). At 10 km R is a 0.09° rotation and **must be applied**,
  because far tiles reach 80 km out (ignoring it would put them ~130 m out vertically).
  - Vehicles: `setClusterPosRelRot(-1, p_new, q_rel)` with q_rel = the rotation R as a quaternion, so velocity is
    rotated consistently. If the engine doesn't rotate velocity, the error is 0.09°, which is acceptable. Also update the
    original/reset transform.
  - Every far-field TSStatic: new transform = R·T_old + t (use `setPosRot`/`setTransform`, never regenerate).
  - The terrain block: request a terrain for the new frame centred at snap256(player_new) **together with** the
    anchor (`anchor_ready` carries the first terrain of the new frame, as in V1). Commit all of the above in **one frame**.
  - **Cameras:** every camera mode must be shifted, not just the free camera. Find the engine's way to translate or
    re-seat the active camera without it re-smoothing from the old position. For example: how `spawn.safeTeleport`,
    `core_camera`'s `onVehicleTeleport`-like hooks, or the camera modes' reset handlers deal with teleports
    (grep lua/ge/extensions/core/camera*.lua and core/cameraModes/*). The orbit camera must stay behind the car with no swing.
- After the rebase, the server streams far tiles for the new anchor in the background. The old-frame tiles (already
  transformed) stay visible and are swapped out progressively as new ones arrive. Nothing disappears first.

## 2. Dynamic-LOD far field (render-only)
- A quadtree in the **current anchor's ENU plane**. Leaf tiles are aligned to a 256 m grid.
  - Levels: L0 = 256 m tiles, L1 = 512 m, … up to L9 = 131 072 m. Tile (L, i, j) covers
    [i·256·2^L, (i+1)·256·2^L) × [j·…).
  - Each tile is a 32×32-cell grid (2048 tris, ~7.5 ms to load), plus **skirts** on all 4 edges (a vertical curtain
    down by max(2 m, 0.02·tileSize), so ≤ 2048 + 4·64 tris). Vertices are true ENU positions relative to the tile
    origin (curvature included), with normals, as in V1.
- Selection (server, recomputed on every pose at ~2 Hz): refine a tile while distance(player, tile) < **K · tileSize**,
  with K = 2.0 (configurable) and min level L0. The far radius is 80 km.
  **Tiles completely inside the current terrain block's valid area are excluded.** Because both are 256 m-aligned,
  the block area is exactly a set of L0 tiles. Tiles on the block boundary get an **inner apron**: one extra cell
  (8 m) extending under the block, lowered by 1.5 m, so no sky shows through where terrain and tile edges differ slightly.
- The server sends diffs: `far_tile` (add) and `far_remove`. Ordering is nearest-first.
  The mod must **never create holes**:
  1. Process adds within a per-frame time budget (default 6 ms: at least 1 tile per frame, more if small).
  2. Apply removals only when the add-queue is empty (or after the replacing tiles for that area have loaded).
- Server-side tile cache key: (anchorId, L, i, j). Files are unique per key. Tiles of a superseded anchor are deleted
  only after the mod has confirmed the rebase and the new set has loaded (`far_done`).
- visibleDistance = 100 km. Verify there is no z-fighting or flicker far away with this; reversed-Z exists.

## 3. Protocol changes (protocol version 2)
mod → server:
- `{"type":"prepare_terrain","requestId":N,"anchorId":A,"cx":m,"cy":m}` (cx, cy multiples of 256)
- `{"type":"commit_terrain","anchorId":A,"cx":m,"cy":m}`: the server now excludes far tiles inside this block.
- `pose` gains `"vx","vy"` (m/s), and the server uses `anchorId` + `x,y,z` for LOD selection.
- `prepare_anchor` and `commit_anchor` are unchanged. `prepare_anchor` may carry `"cx","cy"` hints. The
  anchor's first terrain is centred at (0,0) for a teleport and at snap256(predicted) for a rebase. `anchor_ready` includes
  `"terrain": {cx, cy, heightmap, size, squareSize, zBase, maxHeight}` and `groundZ` (the height at the player position
  for the rebase, or at (0,0) for a teleport).

server → mod:
- `{"type":"terrain_ready","requestId":N,"anchorId":A,"cx","cy","heightmap","size":1024,"squareSize":2.0039138943248533,"zBase","maxHeight"}`
- `{"type":"far_tile","anchorId":A,"key":"L_i_j","level":L,"shape":"...dae","pos":[x,y,z]}`
- `{"type":"far_remove","anchorId":A,"key":"L_i_j"}`
- `far_done` = the current desired set is fully sent (it may be re-sent after later diffs).

## 4. Prefetch and caching (server)
- DEM tiles are already disk-cached. Keep generated terrain heightmaps in an LRU keyed by (anchorId, cx, cy).
- When a pose arrives, the server may speculatively build the terrain for snap256(player + velocity·6 s) ahead of the
  request, so that `prepare_terrain` returns almost at once.
- Delete heightmap files no longer referenced (keep the current one and the last two).

## 5. Acceptance (in-game, tested by the lead)
- Driving 5 km in a straight line produces only small terrain-follow blips (≤ ~50 ms), no camera jumps, and no FPS dips
  lasting seconds.
- At 10 km the origin rebase happens with one ≤ ~80 ms hitch, the orbit camera stays behind the car, and no far tiles
  vanish.
- Far mountains render to 80 km. No cracks are visible between LOD levels or at the terrain edge.


---

<!-- source: SPEC_V1_2.md -->

# BeamNG.Earth v1.2: ground that stays put under the car, no pops nearby, no time warp

Status: design for implementation. Date 2026-10-10. Target BeamNG.drive 0.39.4 (Linux, Vulkan).
This supersedes the parts of `docs/SPECS.md` it changes.

Evidence tags used throughout:
- **[V]** verified: code `file:line`, the game log, binary strings, stock game Lua/shaders, or a cited URL.
- **[M]** modelled: a simulation of the decoded engine dt filter.
  - `scratchpad/timewarp/sim/dtsim.py` is the research model.
  - `scratchpad/lead/v12sched.py` holds my v1.2 scenarios.
  - Scratchpad root: `/tmp/claude-1000/-home-tecnagamer-Documents-BeamNG-Earth/b02246e0-198a-4d55-8cba-7ac6107ad43e/scratchpad`.
- **[I]** inferred, not measured.
- **[P]** must be probed in-game before committing (section 10).

---

## 0. Summary

| # | User complaint | Root cause | v1.2 fix |
|---|---|---|---|
| 2 | The ground under the car changes shape | **[V]** Terrain samples sit at 2048/1022 = 2.0039 m, and every 256 m re-centre is a 127.75-sample shift, so every commit samples the DEM at new points (`server/heightmap.py:19,29-33`). **[V]** Height quantisation is chosen per block (`heightmap.py:60-62`). **[I]** The terrain's own render LOD pops (`$pref::Terrain::lodScale`). | World-locked 2.000 m lattice (256 m = 128 samples). A fixed per-anchor height quantum. Overlapping samples come out bit-identical. Tighter terrain lodScale. |
| 1 | Nearby tiles visibly update / pop | **[V]** Every commit re-keys 18–32 L0 tiles about 1 km away, because the apron mask is part of the key (`farfield.py:82-84`; the game log shows `far_5_0_-2_0_a4.dae` etc. right after each commit). **[V]** The strip uncovered behind the block is only requested after the commit (`earthd.py:528-540`). **[V]** One LOD threshold, no hysteresis, K=2 (`farfield.py:129`). **[V]** Colour seam: far palette (0.36, 0.43, 0.24) next to terrain dirt (0.39, 0.35, 0.27). No fade at all. | Far tiles stop depending on the block. L0 tiles under the block are kept, sunk or hidden, and swapped in the commit frame. Hysteresis plus K per level. A **two-phase vertical crossover** (a temporal geomorph done with transforms only) on every LOD swap. An optional alpha-tested dither dissolve after a probe. Off-screen swaps happen instantly. |
| 3 | "Would dynamic tile sizes work?" | We already have them: a quadtree with 256 m tiles near and up to 131 km far. | Tune K per level, add hysteresis, then use screen-space-error LOD with per-tile error. |
| 4 | Preloading, server or memory | Server builds only what is currently desired, nearest-first. Files are deleted per session. Anchors are arbitrary, so nothing can be reused. | Priority queue (distance × view angle, plus urgency classes). Predicted-pose prefetch. Hidden preload pool in the mod. Deterministic lattice anchors. Persistent disk cache across sessions. Offline pre-cache command. |
| 5 | "Time warp" | **[V]** The engine drives physics from a smoothed dt: clamp, then median-of-3, then a slow EMA. **[V]** Each ~60 ms commit is followed by 23–74 COLLADA imports about 25 ms apart (beamng.log). Those runs pass the median and drag the EMA, so the sim runs at 34% and then 164% speed **[M]**. | A main-thread **frame governor**. A small, smooth per-frame budget (≤2 ms, ramped). Heavy operations (commit, rebase) run isolated, with streaming ramped to zero around them. No streaming in the commit frame. Cheap units (.cdae). Fewer file-watcher events. A new wall-vs-sim metric. |
| 6 | Far-tile import cost (~7.5–25 ms each) | COLLADA XML parse on the main thread, plus the engine writing its own .cdae cache, plus file-watcher events. | Server writes binary `.cdae` directly. Material comes from a static JSON material. No apron variants. Persistent, immutable files. |

---

## 1. Complaint 2: the ground under the car changes shape

### 1.1 Root causes
1. **Non-world-locked lattice [V].**
   - `heightmap.py:19`: `SQUARE = 2*1024/1022 = 2.00391 m`.
   - `heightmap.py:29-33`: sample `i` is at `cx - 1024 + i*SQUARE`.
   - `follow.lua` moves `cx` in multiples of 256 m, i.e. 127.75 samples.
   - So after each commit no sample lands on a previous sample position. The DEM is bilinearly re-sampled at new points, and the surface under the car changes by the DEM interpolation error. That is cm on smooth ground and decimetres on rough ground **[I]**.
   - The terrain mesh triangulation also shifts by a quarter cell.
2. **Per-block height quantisation [V].** `heightmap.py:60-62` sets `zBase = floor(min)-5`, `maxHeight = ceil(max-zBase)+5`, and `q = rint((u-zBase)/maxHeight*65535)`. The quantum changes with each block, so even an identical `u` re-quantises differently. This is a few mm of extra jitter.
3. **TerrainBlock render LOD [V exists / I effect].**
   - The terrain renderer has a distance LOD driven by `$pref::Terrain::lodScale`. Normal is 1.0, High is 0.75; `screenshot.lua:936` sets 0.001 for "best" (`core/settings/terrainQuality.lua:17-27`).
   - `$TerrainBlock::cellsRendered` exists (`core/metrics.lua:241`).
   - Torque-lineage terrain cells switch LOD without geomorphing. This is a candidate for "nearby" terrain popping a few hundred metres out, though not directly under the wheels.
4. **Origin rebase [I].** At a rebase (≥10 km) the block is rebuilt in a frame rotated by about 0.05–0.09°, so the lattice cannot coincide. This is one unavoidable resample per rebase. It is rare and stays as-is (see 1.6).
5. Checked and ruled out:
   - **DEM sampling is deterministic [V]**: `dem.py:185-227`, bilinear on a fixed Mercator pixel grid. Missing tiles are cached as `.404` and produce zeros consistently. Fetch errors raise instead of falling back.
   - **Physics** picks up the new block in the same frame (`core.lua:282`).

### 1.2 Change: world-locked lattice, `squareSize = 2.0`
- `SQUARE = 2.0`, `N = 1024`. Block position stays `(cx-1024, cy-1024, zBase)`.
  - Sample `(gx, gy)` is at world `(cx-1024+2gx, cy-1024+2gy)`. Every sample is an **even-metre lattice point in the anchor frame**.
  - A 256 m move is exactly **128 samples (even)**. That preserves any parity-based diagonal rule, a Torque convention not verified for BeamNG.
- Compute coordinates as **integer lattice index × 2.0** (`k0 = (cx-1024)//2`, `x = (k0+i)*2.0`), not as `cx - half + i*s`. The same world point then gives bit-identical lat/lon in every block.
- **Compute row/column 1023 from real data** instead of repeating 1022 (`heightmap.py:53-54`). If the engine renders the last square, it now renders correct ground.
- **Valid (collidable) area is now (N-2)·2 = 2044 m**: `[cx-1024, cx+1020]` per axis **[V rule, SPECS.md "Terrain edge"]**.
  - `follow.lua`: `REACH = 1020 - EDGE_MARGIN = 420` (was 424). Use the same value in `earthd.predict_centre`.
  - `follow.SQUARE_SIZE = 2.0` and `terrain.SQUARE_SIZE = 2.0` (`terrain.lua:15`, `follow.lua:12`).
- Rejected alternative: `128/63 m` (2.0317). It is not exactly representable, and it overhangs 28 m onto the neighbouring far tiles. That overlap needs runtime holes (`importMaps` has a `holesMap` argument, unverified at runtime) or it z-fights.

### 1.3 Change: fixed global height quantum
- One quantum `Q` per anchor, from the ladder {1/256, 1/128, 1/64, 1/32, 1/16} m (range 65535·Q = 256…4096 m).
  - Pick it at anchor creation from a z10 relief survey of ±15 km: the smallest Q whose range covers the regional relief plus 10%.
  - This is deterministic per anchor, so caches stay valid. The typical value is 1/64 m: ±0.8 cm per sample.
- `zBase(block) = floor((min_u - 8)/64)*64`, a multiple of Q. `maxHeight = Q*65535`, or `Q*65536` if probe **P1** shows the engine divides by 65536.
- Stored height `= zBase + q·Q = Q·round(u/Q)` for any zBase, because zBase/Q is an integer. Overlapping samples are therefore identical. The only residual is the engine's float32 `zBase + q·Q`, ≤1 mm **[I]**.
- If a block exceeds the range (rare cliffs), use the next ladder step for that block only. The one-time difference is ≤ Q/2.

### 1.4 Change: far tiles share the lattice near the block
- L0 tiles are 256 m with 32 cells, i.e. 8 m vertex spacing. Vertices now fall on lattice points.
- Build L0 tiles with **the same DEM zoom as the heightmap** (`anchor.hm_zoom`; today L0 is capped at z14 by `farfield.py:45`) and the **same Q rounding**. L0 vertices then equal the terrain samples bit for bit, so block-edge seams only differ in the sub-8 m detail.

### 1.5 Change: terrain render LOD
- Set `$pref::Terrain::lodScale` to 0.5 while our level is loaded, and restore the user's value on unload. Use `VariableRegistry.set`, as `screenshot.lua:936` does.
- Decide the value with probe **P8** (cellsRendered and frame time at 1.0 / 0.5 / 0.25). The block is only 1024², so even full resolution is about 2.1M triangles.

### 1.6 Rebase (unchanged, documented)
- One resample per rebase, every 6–10 km with lattice anchors (§4). Its magnitude is the DEM interpolation error, cm on roads **[I]**.
- Not worth more complexity in v1.2. The car is moved by the exact rigid transform, as today.

### 1.7 Server / mod / protocol
- **Server `heightmap.py`:**
  - `SQUARE=2.0`, integer-lattice coordinates, real last row/column.
  - `write_png(path, u, Q, zbase)`. `height_at` uses `x0 = cx-1024` and the valid extent `(N-2)*s`.
  - `generate()` returns `Q`, `zBase`, `maxHeight`.
- **Server `earthd.py`:**
  - `Anchor` gains `Q` (relief survey in `new_anchor`).
  - `terrain_msg` sends `squareSize: 2.0`.
  - `predict_centre` uses `REACH=420`.
- **Mod:** `terrain.lua` and `follow.lua` constants. `loadFlat` uses 2.0.
- **Protocol:** `terrain_ready.squareSize = 2.0`, plus `"q": Q` for debugging.

### 1.8 Acceptance test
- **Unit (`server/tests/test_heightmap.py`):**
  - Generate blocks at (0,0) and (256,0) with a synthetic rough `elev_fn`. Assert `q0[:, 128:1023] == q1[:, 0:895]` (uint16 equality, rows flipped consistently).
  - Repeat for (0,256) and the diagonal.
  - Assert that every sample x equals `2*k` exactly.
- **Unit (`mod/tests/test_follow.lua`):** `REACH=420`; targets keep `|p - c| ≤ 420` on both axes.

### 1.9 In-game measurement
- Probe **P1b** (after implementation): snapshot `tb:getHeight` at 2000 random points within 400 m of the car before a commit, then compare after. **Pass: max |Δ| ≤ 0.002 m** (float32). Today the expected value is cm to dm **[I]**.
- Optionally drive a 5 km straight with `castRayStatic` ground-clearance logging. There should be no step at commit frames.

---

## 2. Complaint 1: nearby tiles pop; make them fade in

### 2.1 Root causes
1. **Commit-driven churn [V].**
   - `Tile.key` includes `_a<mask>` (`farfield.py:82-84`), and `commit_terrain → update_far` (`earthd.py:528-540, 587+`) re-keys every block-adjacent tile.
   - beamng.log, my count: after each commit **23, 25, 42, 74 imports** in bursts of 0.57–2.51 s. **18–32 of them are apron re-keys** (`far_5_0_-2_0_a4.dae`, `far_5_1_-1_-5_a8.dae`, …).
   - Each re-key replaces a tile about 0.6–1.5 km from the player with a near-identical one: a visible flicker or pop.
2. **Trailing strip [V].** Tiles for the area uncovered behind the moved block are only selected after `commit_terrain`, so there is a hole until they stream in. It is usually behind the camera.
3. **Single-threshold LOD [V].**
   - `d < K·S`, K=2, no hysteresis (`farfield.py:129`).
   - At the switch, one coarse cell spans `1/(32K)` rad, about **14.6 px** at 1080p and 60° FOV for K=2. The pop amplitude is some fraction of that **[I]**.
   - A player wandering near a threshold flips tiles back and forth.
4. **Block-edge material seam [V numbers / I perception].**
   - The terrain uses a single dirt TerrainMaterial; base colour mean is (0.39, 0.35, 0.27) per `bngEarth_base_b.png`.
   - L0 far tiles use the height/slope palette, about (0.36, 0.43, 0.24) at low elevation (`farfield.py:166`).
   - Each commit moves this colour boundary 256 m. That looks like a "square of different ground" sliding along.
5. **No fade [V].** `farfield.lua:52-76` spawns and deletes outright.

### 2.2 What the engine offers for fading (verified pieces)
- Per-object `instanceColor` alpha × material opacity when the material layer has `instanceOpacity` (`shaders/.../defaultMat.hlsl:254`).
  - `alphaTest` clips in every pass, including depth and shadow (`permutations.h.hlsl:181-183`).
  - Stock Lua fades TSStatics this way: `gameplay/crawl/boundary.lua:112-135`, `freeroam/bigMapMode.lua:150-168`, `missionMarker.lua:169-172` (`updateInstanceRenderData`).
  - Stock materials use `instanceOpacity` (art_shapes.zip `sideMarker/main.materials.json`, translucent v1.5) and `alphaTest`/`alphaRef` (`common.materials.json`).
- **No** shape LOD cross-fade exists. There is **no** Lua-reachable per-object `uVisibility` (the fizzle dither) for TSStatic. `setMeshAlpha` is vehicle-only; `renderFade` is a BeamNGVehicle field.
- Transforms are cheap: 64 `setPosition` calls take 0.4 ms (ARCHITECTURE probe p6).

### 2.3 Change A: far field independent of the terrain block (largest win, no engine risk)
- **Keys are `L_i_j` only.** Delete the apron code (`farfield.py:43-44, 92-103, 207-218`).
- **The server forces L0 over `committed ∪ pending ∪ predicted` blocks.** Tiles overlapping these bboxes refine to L0. Tiles inside them are **included, not excluded**. The 8×8 L0 tiles under a block are always loaded.
- **The mod decides cover state locally** from its committed block bbox `[cx±1024]`:
  - **Edge ring** (the 28 covered tiles on the block perimeter): `setPosition(z - sink)`. `sink` is computed by the server per L0 tile as `max(0, max(tile_surface - lattice_terrain)) + 0.3 m` over its 129×129 lattice. The tile is guaranteed below the terrain everywhere.
  - These sunk tiles act as an under-floor, replacing the apron. Any crack between the terrain edge and the next tile shows ground a few dm lower, never sky.
  - They also fill the 2–4 m strip between the 2044 m valid area and the 2048 m L0 cover on the N/E edges. Probe **P1** tells whether the last square renders.
  - **Interior** (36 tiles): `setHidden(true)`. Zero GPU cost.
- **Commit frame (atomic, inside the governor's heavy slot):** `importMaps` + `setPosition(block)` + `reloadCollision` + `farfield.onBlockCommit(old, new)`.
  - Newly uncovered tiles: unhide or raise to true z.
  - Newly covered tiles: sink (edge ring) or hide.
  - That is at most about 48 `setPosition`/`setHidden` calls, about 0.3 ms **[I, from p6]**.
  - **Zero imports in that frame.**
- **Commit gating (mod `follow.decide`):** commit only when the terrain is ready, `d > 450`, **and every L0 tile in `oldBlock − newBlock` is live**.
  - Hard override at `d > 700 m` (still ≥320 m from the edge).
  - The server streams those tiles at urgency class 0 as soon as `prepare_terrain` arrives.
- Colour continuity:
  - Change the far palette's land ramp below 1500 m to the terrain's macro colour (0.39, 0.35, 0.27), blending to the height palette by about 2500 m.
  - Ship the palette as a static file in the mod (it is deterministic, `farfield.py:165`).
  - A real fix (imagery on both) is a v1.3 item.

### 2.4 Change B: hysteresis and K per level (see §3 for numbers)
- Refine node L when `d < K(L)·S`. Keep it refined while `d < (K(L)+0.5)·S`. The server stores last call's `refined` set per connection.
- Per-area rate limit: a node may not change state more than once per 2 s.

### 2.5 Change C: transitions. Every swap is a crossover, never a pop
A "new nearby tile" always replaces something already visible: its parent, its children, an old-anchor tile, or the terrain. So "fade in" is implemented as a **crossover between old and new**.

The server turns each LOD change into an explicit **swap group** `{add:[keys], remove:[keys]}`, emitted once all adds are sent. The mod runs the group when every add is loaded:

**C1. Off-screen swap (instant).** If the whole group is outside the camera frustum (plus a 10° margin) or more than 30 km away, swap in one frame. This is Cesium's "foveated" / UE's "behind the source" idea **[V, §5 research]**.

**C2. Two-phase vertical crossover (default, transforms only, zero shader risk).**
- Let `Δin ≥ max(new − old)` and `Δout ≥ max(old − new)`. Bound both by `1.2·(err_new + err_old) + 0.2 m`, where `err` is the per-tile geometric error the server now sends.
- **Spawn:** add the new tiles at `z − Δin`. They are completely under the old surface, so there is no visual change.
- **Phase 1 (0.25 s, smootherstep):** raise the new tiles from `−Δin` to 0. The visible surface is `max(new(t), old)`, so every point *rises* continuously to `max(new, old)`.
- **Phase 2 (0.25 s):** sink the old tiles from 0 to `−Δout`. The visible surface `max(new, old(t))` *falls* continuously to `new`.
- **End:** delete the old tiles.
- Result: every surface point moves **monotonically and continuously from the old height to the new height**. This is a per-pixel geomorph done in time, with no shader. It is Google Earth's "child in over opaque parent, then parent out" order (US9105129 **[V]**) realised with rigid transforms.
- **Skirt depth** = `max(2 m, 0.02·S, 2.5·err + 1 m)`, so neighbours never show cracks while tiles move.
- **Cost:** one `setPosition` per moving tile per frame. Cap at 24 concurrent groups; beyond the cap, use C1.
- **Terrain↔tile transitions at a commit** use phase 2 only: newly covered tiles sink over 0.3 s instead of instantly. With the shared lattice (§1.4) the residual difference is sub-8 m detail at ≥574 m, under 1 px **[I]**.

**C3. Optional dither dissolve (only if probe P3 passes).**
- One static far-tile material (§6.2): `alphaTest`, `alphaRef=128`, `instanceOpacity`, `opacityMap = 64×64 blue noise with values in [0.51, 1]` on **UV1**.
- UV1 is world xy scaled per tile, `·64/S`, so the noise has a constant screen frequency at the switch distance (about 5 px per texel at K=3).
- Visible fraction `f` ⇔ `instanceColor.a = 1/(2 − f)`, ramped over 0.3 s, then left at 1 forever.
- Pair it with C2's ordering: new dissolves in over old, then old dissolves out. Depth testing gives the union, so no complementary noise is needed.
- Use C3 for groups that have no geometric parent (initial load after teleport, rebase swaps between differently gridded anchors). Use C2 elsewhere.
- Pre-warm the shader permutation at level load: spawn one tile under the terrain with `a = 0.4`.
- **Fallback if alphaTest fails but translucent works (P2):** use translucent for adds only during the 0.3 s fade, with stock `boundary.lua` timing. This needs a runtime material swap (`skin`, unverified). C2 stays the default either way.

### 2.6 Change D: load replacements early, hidden (§4.4)
Children of nodes about to refine, i.e. inside `(K(L) + v·T/S)·S` along the heading, are prefetched hidden. The swap then costs no import.

### 2.7 Server / mod / protocol (v3)
- **Server `farfield.py`:**
  - `select(px, py, forced_bboxes, prev_refined, kfun, h)` returns `(tiles, refined)`.
  - `build_tile` returns `err` (vs a 65×65 DEM reference) and, for L0, `sink` (vs the 129×129 lattice).
  - It also returns UV1 and the skirt depth computed from `err`.
- **Server `earthd.py`:**
  - `update_far` runs on pose **and** on `prepare_terrain` (pending block) and predicted-block changes.
  - Swap-group computation replaces `flush_removals` for the active anchor. The old-anchor logic is kept for rebases.
- **Mod `farfield.lua`:** rewrite as a tile state machine:
  - States: `queued → loading → loaded-hidden → (crossover) → shown → sunk/hidden-covered → doomed`.
  - Swap-group bookkeeping, cover logic, transition list.
  - Imports are scheduled by the governor (§5).
- **Messages:**
  - `far_tile{anchorId,key,level,shape,pos,err,sink?,state:"group"|"prefetch"}`
  - `far_swap{anchorId,id,add:[...],remove:[...]}`
  - `far_remove{...}` for prefetch evictions and old-anchor removals.
  - `far_done` unchanged.

### 2.8 Acceptance tests
- **Unit (server):**
  - Keys are unchanged when only the block moves.
  - Hysteresis: an oscillating pose ±40 m around a threshold produces 0 swaps after the first.
  - Every swap group's `add` footprint equals its `remove` footprint (no hole, no overlap).
  - L0 `sink` ≥ max(tile − lattice) on a synthetic V-valley.
- **Unit (mod, `test_farfield.lua`):**
  - The invariant "every point of the plane is covered by a shown tile or the committed block" holds at every simulated frame through commits, swaps and rebases.
  - No import runs in a commit frame.

### 2.9 In-game measurement
- beamng.log: **COLLADA/cdae imports within 2 s after a commit = 0** (today 23–74).
- Mod counter of **in-frustum swaps with d < 5 km that were not C2/C3 = 0**.
- Count of `far_*` imports per km driven.
- A recorded drive (same route as `docs/research/perf-session-2026-10-10.jsonl`) reviewed for visible pops.

---

## 3. Complaint 3: dynamic tile sizes

**For the user:** yes, and the game already does it. The far field is a quadtree: tiles are 256 m right next to the drivable area and double in size every ring outward (512 m, 1 km, 2 km … 131 km). Every tile has the same 32×32 grid, so distant tiles are coarser. Making the near tiles smaller would not stop popping by itself. What you notice is when and how a tile is swapped for a finer one. v1.2 fixes that part:
- tiles switch farther away (higher K for the nearest rings);
- they don't flip back and forth (hysteresis);
- they glide into place instead of snapping (crossover);
- they are loaded before they are needed.

Tuning (tile counts computed with `farfield.select` for the player near the block centre **[V computed]**; "+64 covered" = the L0 tiles now kept under the block):

| Setting | Tiles (excl. covered) | L0/L1/L2 | Coarse-cell size at switch |
|---|---|---|---|
| v1.1: K=2 everywhere | 390 | 24/58/60 | 14.6 px |
| **v1.2: K=3 for L1,L2; 2.5 beyond; h=+0.5** | **666 (+64)** | 104/118/88 | 9.7 px near, 11.7 px far |
| K=4 for L1,L2; 3 for L3,L4; 2.5 beyond | 870 (+64) | 204/201/93 | 7.3 px near |
| K=3 everywhere | 762 | 104/118/120 | 9.7 px |

- Recommended: **K(L) = {L1: 3, L2: 3, ≥L3: 2.5}, hysteresis 0.5, min level L0, RADIUS 80 km.**
- Move to the K=4 row only after `.cdae` loads are measured below 2 ms (P5). That row is about 1.25× the import work and draw calls.
- The tighter near values are justified because terrain roughness relative to cell size grows at small scales **[I]**.
- **Phase 6, screen-space error:** refine when `err·f/d > τ` (τ = 2 px near, 4 px beyond 20 km), with the K rule as a floor (`d < 1.5·S` always refines). Flat land then stays coarse and mountains refine, which is Cesium's geometricError model **[V cesium-native]**.
- No in-shape LODs (`base00/_L<px>`): they also switch instantly, and all of them are parsed at import **[V binary strings]**.

**Acceptance:** live tile count ≤ 800 in steady driving. GPU and frame time within +1 ms of v1.1 (perfmon p50).

---

## 4. Complaint 4: preloading (server, disk, memory)

How shipping engines do it **[V unless noted]**:
- **Cesium:** priority = (1−dot)·distance. Parent kept until all children are ready. `preloadFlightDestinations`. `cullRequestsWhileMoving`. 0.25–1 s fades.
- **Frostbite** (supercars, jets): one global priority over every quadtree node, modified by speed and culling, with a fixed pool. Newly streamed data fades in.
- **UE World Partition:** streaming sources with velocity- and angle-weighted cell priority, plus a source placed at a teleport target.
- **MSFS:** draws the best available data with parent fallback, a rolling disk cache, and a manual region pre-cache (cache details are community-sourced).
- **Clipmaps:** only the newly exposed strip is filled; fine samples never move.
- Spider-Man / Forza / The Crew: only the qualitative lesson that streaming must stay ahead of top speed **[unverified numbers]**.

### 4.1 One priority queue (server build order and mod import order)
`key = (class, d · (1 + 1.5·(1 − cos θ)))`, where θ is the angle between the tile direction and the **camera forward**. The pose now carries the camera via `core_camera.getPositionXYZ` / `getForwardXYZ` (`core/camera.lua:1927,1931`) **[V]**.

Classes:
- 0: tiles that gate a terrain commit (the uncover set).
- 1: tiles of a pending swap group that has started loading (keeps groups short).
- 2: current desired tiles.
- 3: prefetch.

Prefetch whose predicted need time is more than 10 s away is dropped (Cesium's cullRequestsWhileMoving).

The server uses a heap in `_stream` instead of `nearest_first` (`farfield.py:138`). The mod re-sorts its local queue every frame with the live camera, because server order is up to 0.5 s stale.

### 4.2 Predicted-pose prefetch (server)
- On each pose, also run `select()` at `p + v·T` for T ∈ {3 s, 6 s} and add the difference as class 3.
- Terrain prefetch already exists (`earthd.maybe_prefetch`). Add: the predicted block's L0 tiles (class 0 once it is the pending block).
- **Before a rebase:** the next lattice anchor is known when the player is about 8 km out (§4.3). Pre-build that anchor's first terrain plus L0–L3 around the predicted entry point at class 3. Pre-fetch DEM tiles for the next 2 blocks along the heading.

### 4.3 Deterministic anchors and a persistent cache
- **Lattice anchors:** latitude every 0.05°; longitude every `0.05°·2^round(log2(1/cos φ))`; the poles are single anchors.
  - Key `a<k>_<m>`.
  - Rebase and teleport choose the nearest lattice anchor, so the player is ≤ about 3.9 km from the origin. Teleport spawns at the target's ENU, not (0,0).
  - The protocol keeps the int `anchorId` epoch (monotonic, as now: `earthd.py on_pose`) and adds `anchorKey`.
- With lattice anchors every artefact is a pure function of `(FORMAT, anchorKey, content key)`:
  - `cache/f<FORMAT>/<anchorKey>/far_L_i_j.cdae`
  - `.../hm_<cx>_<cy>.png`
  - These are immutable and never rewritten, which matters because the engine watches loaded files (`earthd.py:56-58`).
- Path: `<user>/temp/beamngEarth/cache/…`. It is **not** deleted by `_clean_old_sessions` (`earthd.py:149-155`).
- Size-capped LRU (default 3 GB), with an index of last-use times, pruned at start and hourly. Deletes go through the existing rate-limited `queue_delete` (`earthd.py:172-193`).
- **Revisits and second sessions** then cost zero server time and zero file writes.
- **Pre-cache command:** `earthd.py --precache LAT,LON,RADIUS_KM [--route file.gpx]` builds terrain blocks plus L0–L4 tiles offline (MSFS manual cache analogue).
- **DEM in memory:** raise `Dem(mem_tiles)` from 192 to 512 (about 512 MB of float32 512² tiles).

### 4.4 Hidden preload pool (mod)
- Prefetched tiles are created with `hidden = true` and registered within the governor budget, only when classes 0–2 are empty. Stock `ui/arrowGPS.lua:74-87` does register-then-hide **[V]**.
- Revealing one costs no import. Pool cap 150 tiles; the server evicts with `far_remove`.
- Probe **P6** checks the open question of whether a hidden TSStatic really loads its shape at `registerObject` (the research says yes: synchronous `onAdd`).
- Probe **P5** checks whether a re-spawned shape path is served from the engine's resource cache. If it is, hysteresis churn is nearly free.

### 4.5 Server CPU
- Start earthd with `nice -n 10`, and set `OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1` in `main()` before importing numpy.
- Keep `tile_workers=3`, so tile building cannot starve the game's physics threads **[I]**.

### 4.6 Acceptance and measurement
- **Unit:** priority order puts the forward cone first; the predicted set ⊇ next-commit uncover set; cache keys are identical across two server runs.
- **In-game:**
  - `prepare_terrain → terrain_ready` latency p95 < 50 ms (prefetched).
  - Share of swap groups whose adds were already loaded (prefetch hits) > 80% at 30 m/s.
  - Second drive of the same route: server tile builds = 0, file writes = 0.

---

## 5. Complaint 5: the "time warp"

### 5.1 Mechanism [V, decoded by research]
- Each frame the engine clamps raw dt to 1 s, takes the median of the last 3, then applies an EMA with gain 0.025 or 0.075. That smoothed dt is Lua's `dtReal`, and physics simulates `dtReal × timescale` in 0.5 ms steps (max 100 per frame).
- It is located at exe `0x119bdb0`, called from the main loop at `0x11a1928`; physics uses the smoothed value at `0x11a171a`.
- Consequences:
  - **One isolated slow frame:** rejected by the median, so its time is never simulated. You see a hitch.
  - **Two or more adjacent slow frames, or an H,L,H,L pattern:** pass the median, and the slow EMA lags. The sim runs slow, then fast. That is the "smooth lag spike".

### 5.2 Our trigger [V log + M]
- `core.lua:467` commits the terrain (60 ms), then **the same frame** calls `farfield.update()` (`core.lua:529`). That always imports at least one tile (`farfield.lua:185` breaks only after an add).
- The server then streams 23–74 re-keyed and new tiles at about 25 ms intervals (my beamng.log count above).
- Model of that pattern: **sim speed 34% → 164%** over about 1 s, max lag 163 ms **[M]**.
- **Second, rebase-related source [V, `earthd.py:60-62`]:** deleting about 400 files in one burst stalled the game 200–340 ms. The engine's file watcher calls `onFileChanged` and fans out `extensions.hook` per file (`lua/ge/main.lua:1052-1062`).
  - Tile **writes** (`.tmp` plus rename) also reach this watcher **[V path / I cost]**. Probe P9 measures it.
- **Perfmon cannot see the warp [V].** `perfmon.lua:45-52` compares `dtSim` against the smoothed `dtReal` from the same clock.

### 5.3 What the model says about candidate fixes (`scratchpad/lead/v12sched.py`, baseline 11.5 ms) [M]

| Pattern | Lost sim time / max lag | Worst 100 ms sim speed |
|---|---|---|
| v1.1: 60 ms commit + 15×25 ms imports | 163 ms | 34% … 164% |
| Isolated 45 ms commit (2 quiet frames each side) | 33.5 ms lost (one hitch) | 67% in that one bucket (hitch, not warp) |
| **8 ms import every 3rd frame (H,L,L), sustained** | **800 ms lost over 300 frames** | **77% sustained: slow motion** |
| 22 ms import every 3rd frame, sustained | 2.2 s lost | 57% |
| 8 ms import every frame, 200 frames | 106 ms | 66% … 153% |
| +2 ms per frame, step | 26 ms | 88% … 114% |
| **+3 ms per frame, ramped over 40 frames** | 40 ms (repaid) | **93% … 112%** |
| +1.5 ms per frame, step | 20 ms | 91% … 112% |

Two conclusions:
- **Correction to the research recommendation:** "isolate heavy frames" is right for *rare* events (commit, rebase). It is **wrong for sustained streaming**: every isolated spike's time is dropped, which is continuous slow motion.
- Streaming must be **small, smooth, ramped** work per frame. That requires cheap import units (`.cdae`, §6).

### 5.4 Change: frame governor (`mod/.../beamngEarth/governor.lua`, new)
- **Clock:** the wall frame time `W` from `hptimer` at `onUpdate` entry (not `dtReal`). `base` = median of the last 64 non-heavy frames.
- **Streaming budget `b` (ms):**
  - Ramps toward `bT` (default **2.0 ms**, configurable 1–4) at +0.05 ms/frame while there is work.
  - Ramps down at −0.05 ms/frame when idle.
  - Ramps down at −0.1 ms/frame when a heavy op is pending.
- **Token bucket:** `tokens = min(tokens + b, 2·maxUnit)`. Run units (import, delete, reveal) while `tokens ≥ est(unit)`, where `est` is an EMA per unit kind, scaled by triangle count. Subtract the measured cost.
  - **No "at least one per frame" rule.** Remove it from `farfield.lua:175-187`.
- **Heavy slot** (terrain commit, rebase phase 2, teleport): allowed only when `b == 0` and the last 2 frames were ≤ `base + 1.5 ms`.
  - Afterwards force 2 quiet frames (no streaming), then ramp up again.
  - Worst-case delay is about 25 frames (b 2→0 at 0.1/frame), about 2 m of extra travel at 30 m/s per 0.1 s.
  - `follow.decide`'s 'commit' becomes a *request* to the governor.
- **Loading mode:** after a teleport (car being placed) or below 1 m/s for over 3 s, `bT = 8 ms`. A warp is invisible there; this speeds up the initial fill.
- **Interim, until `.cdae` lands:** DAE units cost 7.5–25 ms. Use density-ramped streaming (budget as a fraction of frames, ramped over 40 frames). Modelled at 79% … 137%: still a warp, but rarer once §2.3 removes the 18–32 re-keys per commit. Ship §2.3 and §6 together if possible.
- **File-watcher hygiene:**
  - Write files once (persistent cache).
  - Keep `DELETE_INTERVAL` rate limiting (`earthd.py:62`) for all deletes, including the engine's `.cdae` duplicates.
  - With direct `.cdae` there are no duplicate engine-written cache files to delete.

### 5.5 Change: trim the commit itself
Probe **P7** splits `importMaps` cost into heightmap decode, material/layer map, `baseTexSize`, and `setPosition`. If `baseTexSize` 1024→256 or dropping a redundant layer-map decode saves ≥10 ms, adopt it. The model gives an isolated 30 ms commit as 18.5 ms lost (one hitch).

The commit stays a single isolated frame. Incremental `setHeight` slicing cannot move the block, because TerrainBlock has no toroidal wrap **[V SPECS.md]**. Rendering the near ground with TSStatics over a render-disabled block is a v1.3 option, outside v1.2 scope.

### 5.6 Change: measurement (`perfmon.lua`)
- In `onPreRender(dtReal, dtSim, dtRaw)` (3rd argument per `lua/ge/main.lua:820` **[V signature / I meaning]**), accumulate wall time (hptimer) and ΣdtSim. Report:
  - `lag = Σwall − Σsim` (min/max per window);
  - per-100 ms sim speed min/max;
  - count of buckets outside [0.9, 1.1];
  - `dtReal − dtRaw` (filter error).
- Tag events in the ring: commit, rebase, import (with ms), delete, file write.
- Update `tools/perfmon.py` to plot speed per 100 ms with event markers.

### 5.7 Acceptance
- **Unit (`mod/tests`):**
  - Governor: given a scripted queue, no heavy op is ever adjacent (±2 frames) to a frame with streaming work.
  - Per-frame streaming spend ≤ `b + maxUnit`.
  - `b` changes by at most 0.1 ms per frame.
- **In-game (10 km at 30 m/s, same route as the 2026-10-10 session):**
  - ≥ 99.5% of 100 ms buckets within [0.9, 1.1] sim speed. Today: windows with minSimRatio 0.78–0.82 at every commit, per `perf-session-2026-10-10.jsonl` **[V]**.
  - Per-commit lost time ≤ 35 ms.
  - No frames over 33 ms except commit and rebase frames.
  - Streaming frames p99 ≤ base + 4 ms.

---

## 6. Cutting far-tile import cost

### 6.1 Server-written `.cdae` (primary)
- The engine already compiles every DAE to a v31 `.cdae` in `<user>/temp/temp/beamngearth/…` **[V]**: about 500–900 orphaned files. A 2048-triangle tile is 77 KB (`delprobe2_0.cdae`).
- `TSStatic` accepts `.cdae` directly (exe `".dae;.dts;.cdae"`, `editor/api/valueInspector.lua:867`) **[V]**.
- The format **[V decoded]**: 8-byte header (`0x007C001F` + header size), a msgpack header map, then an uncompressed msgpack body.
  - The body holds shape info, details, names, meshes (verts 12 B, tverts 8 B, **tverts2 8 B for UV1**, norms 12 B, encodedNorms, primitives, u32 indices, tangents 16 B) and materials.
  - Reference reader: `scratchpad/engine/dl/cdae_dump_info.py`; decoder `scratchpad/engine/scripts/mp.py`.
- New `server/cdae.py`: a numpy writer. **Golden test** against engine-written `lodtest_16_0.cdae` and `lodtest_32_0.cdae`, compared as decoded-structure equality for the same mesh. Copy meshFlags and primitive flag bits from the engine files.
- Keep normals (lighting) and write tangents.
- **Fallback if direct load is refused (P5):** write `x.cdae` beside a stub `x.dae` with an older mtime, at the engine's cache path.
- **Expected** cost is memcpy-like loading, below 2 ms per 2k-triangle tile **[I]**. P5 measures it.

### 6.2 Static material (enables C3 and removes per-session material names)
- Ship `levels/beamng_earth/art/shapes/beamngEarth/main.materials.json`. The level loader auto-loads it (`server/server.lua:200-212`, as noted in `terrain.lua:9-10`).
  - It contains `bngEarthFar_v3` (v1.5, `baseColorMap` = shipped palette).
  - If P3 passes, add to the same material: `opacityMap` = shipped noise, `opacityMapUseUV: 1`, `instanceOpacity`, `alphaTest`, `alphaRef: 128`.
- Tiles reference this material by name. Drop the per-session `self.material` (`earthd.py:125`) and the session palette.

### 6.3 Smaller and fewer
- No apron variants (§2.3). Skirt rows stay at 4×33 vertices.
- Do not go below 32×32 cells: per-triangle throughput is worst for small DAE tiles.
- Interim only: emit DAE floats with `%.3f` positions and `%.3f` normals instead of `%.4f` (`dae.py:13`). This is a modest parse saving **[I]**.

### 6.4 Acceptance and measurement
- **Unit:** golden decode equality; file size ≤ 90 KB per 2k-triangle tile.
- **In-game:** per-import stopwatch around `registerObject` (already in `farfield.lua` budget accounting): **median ≤ 2 ms, p99 ≤ 4 ms**.
- `temp/temp/beamngearth` stops growing.

---

## 7. Protocol v3 (summary)

**mod → server**
- `hello{protocol:3, format:3}`
- `pose{anchorId,x,y,z,vx,vy,lat,lon,speed, cam:{x,y,z,fx,fy,fz,fovDeg}}`
- `prepare_terrain` and `commit_terrain`: unchanged fields. `commit_terrain` no longer changes any far-tile key.
- `prepare_anchor{lat,lon,cx?,cy?}`: the server snaps to a lattice anchor and returns its `anchorKey`.

**server → mod**
- `anchor_ready{…, anchorKey, terrain:{cx,cy,heightmap,size:1024,squareSize:2.0,zBase,maxHeight,q}}`
- `terrain_ready{…squareSize:2.0,q}`
- `far_tile{anchorId,key:"L_i_j",level,shape:".cdae",pos:[x,y,z],err,sink?,state:"group"|"prefetch"}`
- `far_swap{anchorId,id,add:[keys],remove:[keys]}`. The mod runs C1/C2/C3 once all adds are loaded.
- `far_remove{anchorId,key}`: prefetch eviction, or a previous anchor's tile (v1.1 rule kept for rebases).
- `far_done{anchorId,count}`

---

## 8. Prioritised implementation plan

| Phase | Work | Fixes | Est. | Depends on |
|---|---|---|---|---|
| **0** | Perfmon wall-vs-sim metric plus event tags. Run probes P1, P5, P6, P7, P8, P9 (and P2/P3). | measures 5 | 0.5 d | none |
| **1a** | 2.0 m lattice, integer-index coords, real last row, Q ladder. Tests. Mod constants (`REACH=420`). | 2 | 0.5 d | P1 |
| **1b** | Block-independent far field: drop aprons, force L0 over committed/pending/predicted blocks, covered L0 sink/hide with server-computed `sink`, atomic `onBlockCommit`, commit gating, colour ramp. | 1, 5 | 1.5 d | 1a |
| **1c** | Governor: heavy slot isolation, no streaming in commit frame, token bucket with ramp, remove "≥1 per frame". `nice` + thread caps for earthd. lodScale pref. | 5, 2 | 1 d | 0 |
| **2** | `server/cdae.py` with golden tests, static material JSON plus shipped palette, `.cdae` shapes, governor `bT = 2 ms`. | 6, 5 | 2 d | P5 |
| **3** | Hysteresis + K(L); per-tile `err`; skirt depth from err; swap groups; C1 off-screen swap; **C2 vertical crossover**; transition cap. | 1, 3 | 2 d | 1b, 2 |
| **4** | Priority heap (classes, camera angle) on server and mod; predicted-pose prefetch; hidden preload pool; DEM LRU 512. | 4, 1 | 1.5 d | 3, P6 |
| **5** | Lattice anchors (`anchorKey`), persistent cache plus LRU, next-anchor pre-build, `--precache`. | 4, 5 | 2 d | 2 |
| **6** (opt.) | C3 dither dissolve (if P3); SSE-based selection; quadrant cutting; imagery and colour unification. | 1, 3 | 2–3 d | P3 |

Ship 1a, 1b and 1c together as v1.2-alpha. They address complaints 2 and 1 (the main pops) and 5 (removes the import burst after commits). Then ship 2 quickly: without `.cdae` the smooth budget cannot be met.

---

## 9. Acceptance drive (lead, in-game, after phase 3)
Same route as the 2026-10-10 perf session, 10 km at about 30 m/s, orbit camera, perfmon loaded:
1. P1b: max |Δheight| within 400 m of the car across every commit ≤ 2 mm.
2. 0 imports within 2 s of each commit. 0 non-transitioned in-frustum swaps within 5 km.
3. ≥ 99.5% of 100 ms buckets with sim speed in [0.9, 1.1]. Per-commit lost time ≤ 35 ms.
4. Import median ≤ 2 ms, p99 ≤ 4 ms. Live tiles ≤ 800. p50 frame time within +1 ms of v1.1.
5. Rebase: one hitch ≤ 80 ms. No far tiles vanish. With pre-built next anchor, new-frame tiles complete in < 3 s.

---

## 10. Probes to run before committing to a choice
Run them through the user's console or the lead's MCP session. Each returns `jsonEncode`. Pause physics where noted, and restore the world afterwards with `beamngEarth_core.teleport(lat, lon)`. Helper files are written by small Python snippets into `<user>/temp/beamngEarth/probe/`.

### P1: quantisation formula, valid area, last-square rendering (decides `maxHeight = Q·65535` vs `Q·65536`, and the N/E gap width)
Python helper:
```python
import os, numpy as np; from PIL import Image
d = os.path.expanduser('~/.local/share/BeamNG/BeamNG.drive/current/temp/beamngEarth/probe'); os.makedirs(d, exist_ok=True)
q = np.minimum(np.arange(1024) * 64, 65535).astype(np.uint16); q[1023] = 65535
Image.fromarray(np.ascontiguousarray(np.tile(q, (1024, 1)))).save(d + '/q_x.png')
```
Lua:
```lua
local tb = scenetree.findObject('bngEarthTerrain')
be:setPhysicsRunning(false)
local H = 65535/64
local L = '/levels/beamng_earth/art/terrains/beamngEarth_layer_1024.png'
local ok = tb:importMaps('/temp/beamngEarth/probe/q_x.png', 2.0, H, '', {'beamngEarthDirt'},
  {{path=L, selected=false, material='beamngEarthDirt', materialId=0, channel='R', channelId=0}}, false)
local x0, y0, z0 = 4096, 4096, 100
tb:setPosition(vec3(x0, y0, z0)); be:reloadCollision()
local r = {ok=ok, sq=tb:getSquareSize(), hsu=tb:getHeightScaleUser(), s={}}
for _, gx in ipairs({0,1,2,511,512,1000,1020,1021,1022,1023}) do
  local h = tb:getHeight(vec3(x0 + 2*gx, y0 + 1000, 0))
  r.s[#r.s+1] = {gx=gx, q=math.min(gx*64,65535), dz=h and (h - z0) or 'nil'}
end
r.mid = tb:getHeight(vec3(x0 + 1023, y0 + 1000, 0)) - z0          -- between gx 511 and 512
for _, dx in ipairs({2039.9, 2041, 2043, 2045, 2047}) do
  local hit = Engine.castRay(vec3(x0+dx, y0+1000, z0+3000), vec3(x0+dx, y0+1000, z0-10), true, true)
  r['render_'..dx] = hit and (hit.pt.z - z0) or 'miss'
end
be:setPhysicsRunning(true)
return jsonEncode(r)
```
- **Pass/decide:**
  - `dz/q == 1/64` (±1e-5) means the engine divides by 65535. `0.015624762` means 65536.
  - `dz` at gx 1021/1022 vs the block z gives the valid edge.
  - `render_2045 ≈ 1024` means the last square renders (2 m gap). `miss` or ≈0 means a 4 m gap.
  - Also take a screenshot of the edge.

### P1b: overlap identity across a commit (after phase 1a)
```lua
-- A) just before a commit (watch the UI 'to commit' distance):
local tb = scenetree.findObject('bngEarthTerrain'); local c = getPlayerVehicle(0):getPosition()
BNGE_SNAP = {}; math.randomseed(7)
for i = 1, 2000 do local a, d = math.random()*6.2832, math.sqrt(math.random())*400
  local x, y = c.x + d*math.cos(a), c.y + d*math.sin(a); BNGE_SNAP[i] = {x, y, tb:getHeight(vec3(x, y, 0))} end
return #BNGE_SNAP
-- B) right after 'terrain block now at' appears in the log:
local tb = scenetree.findObject('bngEarthTerrain'); local m, n = 0, 0
for _, s in ipairs(BNGE_SNAP) do local h = tb:getHeight(vec3(s[1], s[2], 0))
  if h and s[3] then n = n + 1; m = math.max(m, math.abs(h - s[3])) end end
return jsonEncode({n = n, maxAbsDelta = m})
```
**Pass:** `maxAbsDelta ≤ 0.002`. Run once before 1a for the baseline.

### P2: Lua/JSON Material overrides a DAE effect, and translucent instance alpha works on a TSStatic
Python helper: write a 32×32 tile DAE with material `bngEarthProbeFade1`:
```python
import sys; sys.path.insert(0, './server'); import dae, os, math
d = os.path.expanduser('~/.local/share/BeamNG/BeamNG.drive/current/temp/beamngEarth/probe')
p, uv, t = dae.grid(32, 8.0, lambda x, y: 3*math.sin(x*0.05)); dae.write_grid_dae(d + '/fade1.dae', p, uv, t, material='bngEarthProbeFade1')
```
Lua:
```lua
local m = createObject('Material')
m:setField('mapTo', 0, 'bngEarthProbeFade1')
m:setField('diffuseColor', 0, '1 0 0 1')        -- red = our Material won over the DAE's grey effect
m:setField('instanceOpacity', 0, '1')
m.translucent = true
m.canSave = false
m:registerObject('bngEarthProbeFade1Mat')
local o = createObject('TSStatic')
o:setField('shapeName', 0, '/temp/beamngEarth/probe/fade1.dae')
o:setField('collisionType', 0, 'None'); o.useInstanceRenderData = true; o.dynamic = true; o.canSave = false
local cx, cy, cz = core_camera.getPositionXYZ(); local fx, fy = core_camera.getForwardXYZ()
o:setPosition(vec3(cx + fx*80 - 128, cy + fy*80 - 128, cz - 6))
o:registerObject('bngEarthProbeFade1Obj'); scenetree.MissionGroup:addObject(o)
function BNGE_A(a) local t = scenetree.findObject('bngEarthProbeFade1Obj')
  t:setField('instanceColor', 0, string.format('1 1 1 %.3f', a)); t:updateInstanceRenderData() end
BNGE_A(0.3)
return 'screenshot now; then BNGE_A(1)'
```
- **Pass:** red and see-through at 0.3, opaque at 1.
- If the tile is grey, a mapTo Material does not override an already-parsed DAE effect. Then use the `.cdae` path (no effect) or a JSON material loaded before the first tile.

### P3: alpha-tested dither dissolve via instanceOpacity × opacityMap(UV1) (decides C3)
Prerequisites:
- Extend `dae.write_grid_dae` with a TEXCOORD `set="1"` stream: UV1 = `(x, y)·64/256`.
- Write a 64×64 RGBA noise PNG with values in [130, 255] in every channel to `probe/noise64.png`.
- Write `probe/main.materials.json`:
```json
{"bngEarthProbeDissolve": {"name": "bngEarthProbeDissolve", "mapTo": "bngEarthProbeDissolve", "class": "Material",
  "version": 1.5, "alphaTest": true, "alphaRef": 128, "castShadows": true,
  "Stages": [{"baseColorMap": "/temp/beamngEarth/probe/pal.png", "opacityMap": "/temp/beamngEarth/probe/noise64.png",
              "opacityMapUseUV": 1, "instanceOpacity": true, "metallicFactor": 0, "roughnessFactor": 1}, {}, {}, {}]}}
```
Lua:
```lua
loadJsonMaterialsFile('/temp/beamngEarth/probe/main.materials.json')
local o = createObject('TSStatic')
o:setField('shapeName', 0, '/temp/beamngEarth/probe/dissolve.dae')   -- material 'bngEarthProbeDissolve', 2 UV sets
o:setField('collisionType', 0, 'None'); o.useInstanceRenderData = true; o.dynamic = true; o.canSave = false
local cx, cy, cz = core_camera.getPositionXYZ(); local fx, fy = core_camera.getForwardXYZ()
o:setPosition(vec3(cx + fx*150 - 128, cy + fy*150 - 128, cz - 8))
o:registerObject('bngEarthProbeDissolveObj'); scenetree.MissionGroup:addObject(o)
function BNGE_D(f) local t = scenetree.findObject('bngEarthProbeDissolveObj')
  t:setField('instanceColor', 0, string.format('1 1 1 %.4f', 1/(2 - f))); t:updateInstanceRenderData() end
BNGE_D(0.5)
return 'screenshot at f = 0, 0.25, 0.5, 0.75, 1 (call BNGE_D(f)); watch the shadow and the GPU frame time'
```
- **Pass:** the visible pixel fraction is close to f; the shadow is dithered consistently; no shimmer at a standstill; frame-time delta < 0.3 ms for one full-screen tile vs the opaque material.
- **Fail:** the tile is fully visible or fully hidden at all f → keep C2 only.

### P5: `.cdae` direct load, cost vs DAE, resource-cache reuse
```lua
local function spawn(shape, name)
  local t = hptimer(); t:stopAndReset()
  local o = createObject('TSStatic'); o:setField('shapeName', 0, shape); o:setField('collisionType', 0, 'None')
  o.canSave = false; o:setPosition(vec3(0, 0, -2000)); o:registerObject(name); scenetree.MissionGroup:addObject(o)
  return t:stopAndReset(), o
end
local r = {}
local cd = '/temp/temp/beamngearth/lodtest_32_0.cdae'
r.cdaeExists = FS:fileExists(cd)
r.cdae1, a = spawn(cd, 'bngeP5a')
r.cdae2, b = spawn(cd, 'bngeP5b')                                   -- same path again: resource cache?
r.dae1, c = spawn('/temp/beamngEarth/probe/fade1.dae', 'bngeP5c')    -- fresh DAE (written by P2 helper)
r.dae2, d = spawn('/temp/beamngEarth/probe/fade1.dae', 'bngeP5d')
for _, o in ipairs({a, b, c, d}) do o:delete() end
return jsonEncode(r)
```
- **Pass:** `cdae1` loads (non-nil object, visible when moved into view) and `cdae1 ≤ 2.5 ms`.
- `cdae2`/`dae2` ≪ the first load means shapes are shared, which makes re-spawn cheap.

### P6: hidden preload really front-loads the cost
```lua
local t = hptimer(); t:stopAndReset()
local o = createObject('TSStatic'); o:setField('shapeName', 0, '/temp/beamngEarth/probe/fade1.dae')
o:setField('collisionType', 0, 'None'); o.canSave = false; o.hidden = true
local cx, cy, cz = core_camera.getPositionXYZ(); local fx, fy = core_camera.getForwardXYZ()
o:setPosition(vec3(cx + fx*80, cy + fy*80, cz - 6)); o:registerObject('bngeP6'); scenetree.MissionGroup:addObject(o)
local reg = t:stopAndReset()
BNGE_P6 = o:getID()
return jsonEncode({registerMs = reg})   -- then, a few frames later, unhide and read perfmon's worst frame:
-- scenetree.findObjectById(BNGE_P6).hidden = false
```
- Use a fresh DAE name so it is not cached.
- **Pass:** `registerMs` is about the full import cost, and the unhide frame is within +1 ms of base (perfmon `worst`).
- **Fail:** the load is deferred to first render, so prefetch must be "visible but under the terrain" instead of hidden.

### P7: importMaps cost breakdown (decides commit trimming)
Extend `probes/p9_import_variants.lua` to 1024², 2.0 m, the current heightmap (`st.block` path), with `hptimer`:
- variants A_full, B_matsNoTex, C_none;
- `tb:setField('baseTexSize', 0, '256')` vs `'1024'`;
- a separate timing of `tb:setPosition` and `be:reloadCollision()`.

**Decide:** adopt any variant that saves ≥ 10 ms and still renders the dirt material.

### P8: terrain render LOD
```lua
local r = {}
for _, s in ipairs({1.0, 0.5, 0.25}) do
  VariableRegistry.set('$pref::Terrain::lodScale', s)
  r[tostring(s)] = getConsoleNumber('$TerrainBlock::cellsRendered')
end
return jsonEncode(r)  -- read each value one frame after setting (run three times, one scale per call), plus perfmon p50
```
**Pick:** the lowest scale whose p50 frame-time cost is ≤ 0.5 ms. Check visually for distant terrain popping while driving.

### P9: file-watcher cost of tile writes and deletes
- With the game idle on our level, run a Python loop that writes N 80 KB files per second into `temp/beamngEarth/probe/w/` via tmp + rename, for N = 5, 20, 50 per second.
- Then delete them at the same rates.
- Record perfmon p50/p99 and maxMs per window.
- **Decide:** the write and delete rate limits. If writes cost > 0.2 ms each, the persistent cache (§4.3) becomes phase 2 priority.

### P10: confirm the dt arguments (validates the perfmon redesign)
```lua
-- 600 frames: compare Σ dtRaw (3rd onPreRender arg) with Σ hptimer wall
-- (implement in perfmon: M.onPreRender = function(dtReal, dtSim, dtRaw) ... end)
```
**Pass:** Σ dtRaw is within 1% of Σ wall. dtReal lags dtRaw after an injected 60 ms `os.clock` busy-wait.

---

## 11. Open risks and questions
- **C2 crossover visuals [I]:**
  - Motion amplitude equals the true LOD error, spread over 0.5 s.
  - If err bounds are wrong, a child may poke through early (a pop of that size). The server's err is measured against a 2× DEM reference, so there is margin.
  - Skirts must exceed Δ.
- **P1 fails** (the engine stores heights differently): fall back to identical *quantised* q via a fixed zBase per anchor region. The bit-identity claim then becomes ≤ 1 quantum.
- **P2/P3 fail:** C2 alone covers complaint 1. C3 is optional.
- **`.cdae` refused or version mismatch:** the stub-DAE fallback, then compileCollada. Keep the DAE path behind a flag and check the version word (0x007C001F).
- **Lattice anchors** change teleport spawn coordinates (player ≤ 3.9 km from the origin). Precision there is still about 0.25 mm in float32 **[I]**.
- **The commit hitch remains** (one isolated frame of about 30–45 ms, ≈ 18–34 ms of sim time skipped) until P7 trimming or a v1.3 near-ground redesign.
- **The orbit camera can look backwards:** priorities and C1 use the camera, not the vehicle velocity.
---

## 12. Probe results (in-game, 2026-10-10, lead): binding for implementation
| Probe | Result | Decision |
|---|---|---|
| **P1** quantisation/edge | Measured dz/q = **0.0156247616 = H/65536**, so the engine computes **h = q · maxHeight / 65536**. Samples gx 0..1022 return heights via getHeight; gx 1023 returns the block z via getHeight, **but physics (castRayStatic) hits up to x = 2045.x** (interpolating toward sample 1023) and misses at 2047. | Use **maxHeight = Q · 65536** (Q = fixed quantum, e.g. 2^-k m) and zBase a multiple of Q, so the same world height maps to the same q in every block. Physics valid width = (N-1)·s = 2046 m with s = 2.0; the N/E strip from 2046 to 2048 is a **2 m gap** that far tiles must cover. Write real DEM data into row/col 1023 (no duplicate edge). |
| **P7** importMaps cost | 1024² real heightmap, 2.0 m: **~42 ms warm, ~59 ms on first read**. setPosition 0.02 ms, reloadCollision 1.6 ms. baseTexSize 1024/256/128: no difference. Without material/layer map: 35.5 ms, but it renders the placeholder. | The commit floor is ~42 ms (+cold read). Isolate it (governor). Keep the material. Optional: pre-read the PNG (touch/read a few frames before the commit) to warm the OS cache. |
| **P5** .cdae direct | TSStatic with an engine-written **.cdae shapeName loads fine**. 2k-tri .cdae first load **3.4 ms** (likely includes one-time material init); **8k-tri .cdae 1.5 ms**; 2k-tri DAE 8.3 ms. Re-spawning the same path: **0.12–0.24 ms** (resource cache shared). | **Server writes .cdae** (phase 2 is a go). Persistent, reused paths make re-spawns ~free. |
| **P6** hidden preload | A TSStatic created with hidden = true pays the **full import at registerObject (9.4 ms)**. Unhiding produced no measurable frame cost. | Hidden preload pool works: load ahead hidden, show at swap time for free. |
| **P2** material override + translucent instance alpha | A Lua-created Material with mapTo = the DAE material name **overrides the DAE effect** (tile rendered red). **instanceColor alpha 0.3 vs 1.0 made no visible difference** (translucent = true, instanceOpacity = 1, useInstanceRenderData, dynamic, updateInstanceRenderData). | Material override: usable (static JSON material OK). **Translucent instance fade: FAILED in this setup**, so implement **C2 vertical crossover** (transform-only) as the transition. C3 dissolve stays optional, after a proper P3 probe. |
| **P9** file watcher | Writing/deleting **never-loaded** 80 KB files at 5/20/50 per second: no frame-time change (window unfocused, 30 fps cap, so small costs may be hidden). Observed live: deleting ~400 **loaded** tile files in one burst ~30 s after each rebase caused **200–340 ms frames (4/4 rebases)**. | Server deletes old files **rate-limited at 5/s** (already implemented: `DELETE_INTERVAL`, test enforces non-burst). With a persistent cache, deletes become rare. |
| P3, P8, P10 | Not run. | P8: leave lodScale default for now. P10: perfmon already records hptimer wall plus dtSim. |

Live perf session (2026-10-10, ~45 min, docs/research/perf-session-2026-10-10.jsonl):
- Terrain-follow commits 57–63 ms, i.e. one 71–84 ms frame.
- Rebase 61–65 ms, followed by an 8–11 s far-tile reload at ~44 fps.
- **Time-warp correlation:**
  - samples with far-tile churn: 6.6 slow-sim frames per 2 s, minimum ratio 0.87;
  - samples with a terrain-follow: 9.5 per 2 s, minimum ratio 0.83;
  - no churn: 1.0 per 2 s.
- Server: 3–6% CPU, RSS levels at ~400–415 MB.


---

<!-- source: SPEC_V1_3.md -->

# BeamNG.Earth v1.3: satellite imagery, unified near/far visuals, no visible terrain updates

Builds on v1.2 (docs/SPECS.md + §12 probe results, server protocol v3). Everything not mentioned
here stays as in v1.2. Written 2026-10-10 by the lead from user feedback and in-game probes.

## User feedback on v1.2 (2026-10-10)
1. "Still seeing terrain get updated very close to me, it's disorienting."
2. "There's a hard border in the distant terrain colours" — confirmed in-game: brown terrain-block dirt
   next to near-white far tiles (the far palette whitens with elevation), see
   docs/research/v13_investigation/border_high.png.
3. "They pop in as terrain loads."
4. Free hand to improve visuals.

## In-game findings (lead, 2026-10-10) — binding
| Finding | Evidence |
|---|---|
| **Cause of #1 (main part): terrain material texture repeats not dividing the 256 m follow step.** Macro 80 m and base 512 m made 24% of the view change at every commit. **Fixed already** (macro 64 m, base 256 m, detail 2 m) in tools/make_level_assets.py + level JSON: the fixed-camera diff across a commit went from mean 20.8 to 2.9 (only the moving car and a distant far-tile swap changed). | docs/research/v13_investigation/A*/B*/diff_*.png |
| **Per-tile satellite textures on far tiles work.** A Lua-created Material with mapTo = the .cdae's material name and colorMap = a texture file renders the imagery on the TSStatic. Material creation 0.13–0.46 ms; tile spawn incl. texture 2.5–3.5 ms (jpg/png/dds all work; first-ever jpg 15 ms one-time). | docs/research/v13_investigation/sat_probe.png, probes/v12/p_sat.lua |
| **Swapping the TerrainBlock material's base colour texture at runtime triggers terrain texture packing: a 121 ms frame** ("Texture added for packing, because cache not found: /temp/art/terrainMaterialCache/…"). Doing that at every terrain-follow commit is unacceptable. → Do NOT put imagery on the TerrainBlock. | lead probe |
| Mesh Material supports detailMap / detailNormalMap (+ detailMapUseUV, detailScale-like fields) for close-up grain. | editor/materialEditor.lua:268,1295,1346; exe strings |
| A render-disabled TerrainBlock (setRenderEnabled(false)) stays fully collidable. | ARCHITECTURE.md TerrainBlock probes |
| Imagery sources reachable, no key: **USGS ImageryOnly** `https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}` (public domain, US only, z≤16 ≈1.9 m/px at 36°N, 256 px JPEG, z17 = 404); **EOX s2cloudless-2023** `https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2023_3857/default/g/{z}/{y}/{x}.jpg` (global, ~10 m, CC BY-NC-SA 4.0 — personal non-commercial use with attribution "Sentinel-2 cloudless 2023 by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2023)"); EOX 2016 `s2cloudless_3857` (CC BY 4.0) as last fallback. All Web-Mercator XYZ, 256 px. | lead fetch test, scratchpad/imagery/montage.png |
| Pillow 12 can save DDS with pixel_format='DXT1'. Whether it writes mipmaps must be verified (missing mips ⇒ shimmering). | lead |

## Design

### A. Satellite imagery on every visual tile (server)
- New `server/imagery.py`: source chain USGS (only where it returns real data — detect 404 / blank /
  uniform tiles) → EOX 2023 → EOX 2016; disk cache `~/.cache/beamng-earth/imagery/<source>/<z>/<x>/<y>.jpg`
  with remembered 404s (like dem.py), polite User-Agent, a small fetch pool (≤6 concurrent), in-memory
  LRU of decoded tiles.
- Per far tile: render a texture of the tile's ENU footprint (same footprint as its geometry) by sampling
  imagery at each texel centre: ENU (current anchor frame) → lat/lon → Web-Mercator pixel at a zoom whose
  ground resolution ≈ the texel size (never finer than the source max). Bilinear. Texture size by level:
  finest near levels 512², others 256². Write **DDS DXT1 with a full mip chain** (verify Pillow output; if
  Pillow writes no mips, write them yourself: DXT1 blocks per mip with a numpy BC1 encoder, or fall back to
  PNG and let the engine build mips — measure load cost in tests and document the choice).
- Per-tile material name `bngEarthSat_<anchorId>_<key>` written into the .cdae (2026-10-16: a pooled name
  `bngEarthFar_<session>_<n>` instead, server/matslots.py: the engine's frame cost grows with every Material ever
  made, so the names and their Materials are re-used by later tiles); texture file next to the
  .cdae with a unique name. UV0 = 0..1 across the footprint (skirts/aprons reuse edge UVs). UV1 =
  world-locked detail UVs = (x, y)/DETAIL_M in the anchor frame (continuous across tiles) for the detail map.
- Brightness/colour: imagery has baked shadows; apply a mild global tone curve (configurable) so it sits well
  under BeamNG lighting; keep sources' relative colours (blend USGS/EOX at coverage edges is out of scope).

### B. Near ground drawn by mesh tiles; TerrainBlock physics-only (default `--near-visual mesh`)
- The terrain block keeps doing physics exactly as in v1.2 (lattice, quantum, follow, commits), but
  `setRenderEnabled(false)` (mod) when near-visual = mesh.
- Add finer quadtree levels below L0: L-1 = 128 m tiles (4 m spacing), L-2 = 64 m tiles (2 m spacing,
  32×32 cells). L-2 vertices must coincide with the physics lattice (world positions multiples of 2 m) and use
  the **identical quantised heights** the terrain PNG uses (same anchor quantum q / zBase rule) and the
  **same triangle diagonal pattern as BeamNG/Torque TerrainBlock** (determine it from Torque3D source —
  a copy is in scratchpad/t3d from earlier research, or WebFetch github.com/TorqueGameEngines/Torque3D
  terrCollision/terrCell — and verify with a unit test against our own collision assumptions), so the visible
  ground equals the collision surface within float precision at L-2.
- Selection: refine with K per level as v1.2, plus min-level rule near the player: L-2 within ~150 m,
  L-1 within ~400 m (configurable). Because the terrain is invisible there is **no block-exclusion region,
  no covered/sunk L0 handling, no apron, no 2 m gap** in mesh mode — remove those paths from the mesh-mode
  selection (keep them for `--near-visual terrain`).
- Hysteresis + crossovers from v1.2 apply to all levels; near-level swaps happen when out of view where
  possible (behind the car / outside the cone).

### C. Materials (mod)
- On `far_tile` with a `material` + `texture` field, create (once) a Material: mapTo = material name,
  colorMap = texture, detailMap = a stock detail texture (pick a neutral grey ground detail from
  /assets/materials/terrain/… and verify the path exists), detailMapUseUV = 1, plus sensible roughness;
  canSave = false; register. Delete the Material when its last tile is deleted. Material creation and
  texture load count against the governor budget (cost estimates from measurements: ~0.3 ms + ~3 ms).
- Mesh mode: `tb:setRenderEnabled(false)` after each import (verify it persists across importMaps).
- Attribution line in the UI: "Imagery: USGS The National Map (public domain); Sentinel-2 cloudless by EOX
  (CC BY-NC-SA 4.0 / CC BY 4.0)" + elevation credits.

### D. Pop-in (#3)
- In mesh mode the whole visible world is one tile system: every in-view swap uses the v1.2 C2 crossover
  (rise/sink) — remove the 30 km "always instant" rule for in-view tiles (keep a transition cap).
- Initial load after teleport stays immediate (loading mode).
- Server: hysteresis band ≥ 25% of the switch distance to stop flip-flopping near thresholds.

### E. Protocol v4
- `hello.protocol = 4`; `hello.nearVisual = "mesh"|"terrain"`.
- `far_tile` gains `material` (string) and `texture` (VFS path) and `detail` (bool: has UV1).
- Everything else unchanged. Keep the mod tolerant of v3-style tiles (no material field ⇒ static palette
  material) so `--imagery off` still works.

### F. Flags (server)
`--imagery usgs,eox2023,eox2016|off` (default the full chain; 2026-11-23: eox2023 removed, CC BY-NC-SA 4.0, see
server/README.md "Imagery"), `--near-visual mesh|terrain` (default mesh),
`--tex-near 512 --tex-far 256`, `--tone 1.0`.

## Acceptance (offline tests + lead in-game)
- Offline: imagery reprojection test (a known lat/lon landmark lands on the right texel), DDS has mips (or
  documented PNG choice), L-2 mesh heights == terrain PNG heights at every vertex, diagonal pattern test,
  selection with no gaps/overlaps in mesh mode, protocol agreement v4, simulated drive (modsim) still passes
  governor limits with the added texture cost, no burst deletes.
- In-game (lead): no visible change near the car across commits (fixed-camera pixel diff ≤ 3 mean);
  no colour border; imagery visible near and far; frame budget like v1.2 (commit ≤ ~65 ms frame,
  streaming p99 ≤ base + 4 ms); far.pops == 0; car never visibly floats/sinks (wheels on the visible ground).


---

<!-- source: SPEC_V1_4.md -->

# BeamNG.Earth v1.4 "Speed": streaming that keeps up at 300 mph and in the air

Status: spec, 2026-10-10, revised after review (the "Review notes" at the end list every finding and
how it was resolved; E = engine review, S = speed review). It builds on v1.3.1 (protocol 4, FORMAT 3;
docs/SPECS.md, docs/ROADMAP.md "Done today") and implements ROADMAP v1.4 items 1 to 6. Anything not
mentioned here stays as in v1.3.1.
Inputs: docs/ARCHITECTURE.md, docs/research/2026-10-10-perf-and-architecture.md ("perf"),
docs/research/2026-10-10-origin-distance.md ("origin"), and the drives in docs/research/sim_v13*,
sim_v131_*.

Markers used below:
- **[V]**: measured in-game, or read in code.
- **[M]**: measured offline for this spec: the real `farfield.select` driven along paths with 4 Hz
  poses, HOLD_S and hysteresis (`demand_check.py`, `flightdemand.py`), or the review's frame-level model
  (`fsim.py`: `farfield.select`, `swap_groups`, `level_size` and a copy of `follow.decide`, with a
  constant cost per unit). Scripts are in the session scratchpad (`v14review/`); M0 moves the demand
  part into `server/tests/test_demand.py` so every [M] demand number is reproducible from the repo.
- **[I]**: inference.
- **[P]**: needs an in-game probe (section 7).

Targets:
- 134 m/s (300 mph) sustained on the ground; up to 200 m/s on the ground (take-off roll) with a warm
  DEM (section 3.5).
- 250 m/s in the air at any altitude up to 10 km, including dives and terrain ahead of the aircraft.
- The visible ground under the car matches the physics surface: the exact level's vertices are the
  physics lattice, and between vertices the mesh differs from the engine's bilinear collision by at most
  |twist|/4 per 2 m square (p99 ≤ 5 cm, max ≤ 31 cm on the v1.3 `p_diag` block). A coarse tile under
  the car never happens (metric `exactMiss` = 0).
- No hole, no fall-through.
- No frame over 50 ms in steady driving; a rebase frame ≤ 45 ms if probe P7 gives a path, otherwise
  ≤ 60 ms and counted separately (section 3.5).
- At least 60 fps mean at 4K.
- Rebases are invisible (no pop, no z-fight).

## 0. Milestones (ordered by value per cost; each one ships alone and leaves the game working)

| M | Roadmap item | What | Key number | Wire | In-game probes first |
|---|---|---|---|---|---|
| M0 | - | Test harness and baselines: GE-side per-frame driver, effective-speed check, v1.3.1 baselines re-measured; `test_demand.py`, `bench_build.py` | runs at ≥ 95 % of nominal speed; no harness frame > 50 ms | none | P0, P1, P8 (+P10), P9, P13 |
| M1 | 3 (tiles) | 64x64-cell tiles at every level. The exact (physics) level becomes L-1 = 128 m at 2 m spacing | demand at 134 m/s (full detail): **49.9 -> 16.0 tiles/s**; objects **811 -> ~330** [M]. Gate: c_eff(300) ≤ 6.2 ms | FORMAT 4, `hello.cells` | P8 |
| M2 | 2 (priority), 3 (throughput) | Flow control (seq-numbered acks, at most W unacked tiles), ETA priority with group classes, one reserved build worker | mod queue ≤ W + 2 = 8 (today it grew to 2041) | protocol 5 | - |
| M3a | 2 (look-ahead), 3 | Server: look-ahead capsule, demand-budget controller (no speed floor), exact corridor with one-level refinement steps, capsule prefetch, parent-texture fallback, post-rebase reload reserve | demand ≤ 0.8 x measured capacity at every speed; exact tiles requested ≥ 2.4 s ahead at 134 m/s | pose `vz`/`cap`, `far_retex` | - |
| M3b | 3 (budget), 4 | Mod: urgent import, no crossover under the car, adaptive budget, `exactMiss`, teleport hold, old-tile sink, speed-scaled rebase prefetch | exactMiss = 0 at 134 m/s with c_eff up to 10 ms (offline) | none new | P13, P14 |
| M4 | 5 | 512² physics block re-centred on a 128 m grid, fast-mode follow, per-size rebase table | commit work **46-48 -> ~18 ms** [I, P2] | `hello.blockSize`, terrain.size 512 | P2 (extended), P7, P11 |
| M1h | 6 (part) | Horizon far field on the ground and in the air: radius and per-tile cull from the line-of-sight horizon (eye height and tile heights above sea level, refraction), disc selection, MAX_LEVEL 10, coarse textures, visibleDistance follows, distance haze | Whitney summit 80 km -> ~310 km visible terrain; +40-90 coarse tiles | `far_tile` levels up to 10 | P12 |
| M5 | 6 | Altitude: ground height from cached data, clearance and time to impact, impact-targeted physics block, 3D capsule LOD, disc far field to the horizon (400 km) | 250 m/s at 300 m AGL: 16.3 tiles/s unscaled, held ≤ 0.8 cap by the controller [M] | `pose_reply` | P12 |
| M6 | 1 | Global (cube-sphere) far tiles in tile-local frames plus a disk cache. **Gated** (section 3.7) | rebase reload ~300 -> ~133 tiles | protocol 5 (frame field) | - |

M0 makes every later in-game number trustworthy. M1 to M3b together fix the 200 mph failure. M4
removes the commit stutters. M5 adds flight. M6 is an optimisation: the post-rebase reload fits
between rebases without it (section 2.6), and section 3.7 gives the gate.

## 1. What fails today

### 1.1 The "200 mph" drive (docs/research/sim_v131_200mph) [V]
The drive was nominally 90 m/s, but `tools/sim_drive.py` moves the car with MCP `set_position`, i.e.
`spawn.safeTeleport(..., true)`, which resets the car and zeroes its velocity
(`GAME/lua/ge/extensions/mcp/tools/vehicle.lua:117-125`; `core.lua:367-376`), and each MCP round trip
slows the step. Effective figures:
- 20 km in 295.8 s = **67.6 m/s** (150 mph), not 90.
- The pose velocity the mod sent was about 0.
- 32 commits = one every **9.2 s**, not 6 s.
- Screenshots and resets make > 50 ms frames by themselves: `sim_v13/summary.json` has 11 such frames
  with only 3 commits. Some of the 55 frames > 50 ms below are harness frames.
- The "40 m/s" `sim_v131_rebase` ran at **32.2 m/s**.

| t (s) | queued | waiting groups | live | old | estCdaeTex (ms) | fps |
|---|---|---|---|---|---|---|
| 1 | 23 | 14 | 883 | 0 | 6.3 | 77 |
| 98 | 924 | 540 | 1087 | 0 | 8.0 | 65 |
| 193 | 2041 | 1417 | 1276 | 0 | 11.9 | 61 |
| 205 (after the rebase) | 589 | 540 | 69 | 1276 | 8.5 | 67 |
| 296 | 1968 | 1461 | 321 | 1276 | 11.9 | 56 |

Other figures from the same drive:
- Imports ran at 11.4/s: 5195 -> 8553 in 295 s.
- 32 terrain commits of 44-49 ms of work each (a 60-65 ms frame).
- One rebase of 71 ms of work (`lastRebaseMs`; the frame was about 85 ms).
- 55 frames over 50 ms; worst frame 160 ms; fps mean 64.1 (52-77).

Near the car only coarse tiles showed, the car floated, and 99 s after the rebase only 321 tiles of
the new set had loaded. M0 re-measures this drive and the 40 m/s baseline with the new driver; until
then the v1.3.1 numbers in this spec are stated at their effective speeds.

### 1.2 Root causes
- **R1: demand is 2.2 times the capacity at the effective 67.6 m/s, 4.5 times at 134 m/s.**
  - The v1.3.1 selection needs about 25 tiles/s at 67.6 m/s [I, between the 40 and 90 m/s rows of
    table 2.1], 33.4 at 90 m/s and 49.9 at 134 m/s [M].
  - The mod's import capacity is about 11/s; the capacity model of section 2.2 predicts 11.2/s against
    11.4/s measured.
- **R2: no backpressure, so the mod replays history.**
  - `Connection._stream` sends every tile as soon as it is built and emits a swap group once its adds
    are *sent*.
  - The server's `shown` therefore runs minutes ahead of the mod.
  - The mod must execute every group in arrival order. A waiting group blocks every later group that
    shares a key (`farfield.lua` M.update step 2), so 1461 groups waited and `live` grew to 1276,
    whereas the desired set is about 811.
  - `peekImport` scans the entire 2000-entry queue for every import.
- **R3: the cost of each import grows with the number of objects.**
  - Over all six v1.3 drives (921 samples) [M from the samples], `estCdaeTex` correlates with
    live + old + deleting + preloaded objects (r = 0.77) and with materials (r = 0.73).
  - Median cost by object count:

    | objects | 700-900 | 900-1100 | 1100-1400 | >1400 |
    |---|---|---|---|---|
    | estCdaeTex (ms) | 4.5 | 5.9 | 8.6 | 11.1 |

  - Fit used for planning: c(n) = c(n0) · (1 + α·(n − n0)) with **α ≈ 0.0016 per object** (the
    800 -> 1000 step; 0.0021 over the whole range). P8 measures α for 64-cell tiles at 300 and 600
    objects. Section 2.2 and the integration drive use this term.
  - `estMaterial` grows the same way, from 0.48 to 1.04 ms.
  - The cause inside the engine is unknown (probe P9). Fewer objects is the mitigation in any case.
- **R4: terrain-follow commits.**
  - Each one is `importMaps` 1024² (~43 ms) + `reloadCollision`, which makes a 60-65 ms frame.
  - Each heavy slot costs streaming budget: L(b) = b²/(2·RAMP_DOWN_HEAVY) + b²/(2·RAMP_UP) + 5·b
    (ramp down, ramp up, 2 + 2 quiet frames and the heavy frame). Today (0.1 and 0.05 ms/frame) that
    is 70 ms at b = 2.
  - The rebase took 71 ms of work: ~45 ms import plus ~26 ms nobody has broken down yet (probe P7).
- **R5: a rebase re-keys every tile.**
  - The quadtree lives in the anchor's ENU plane (`farfield.py` module doc), so about 880 tiles are
    rebuilt even though the old ones are exactly correct after `farfield.transform`.
- **R6: nothing guarantees exact ground under the car.**
  - L-2 tiles have no priority over other tiles apart from nearest-camera import order.
  - The C2 crossover moves an exact tile vertically by up to dIn for 0.5 s, even when it is under the
    car.
- **R7: the server has no notion of build capacity.** Imagery is fetched inside the tile build
  (`earthd.py:430`, synchronous in a worker); only the next 12 queued tiles are prefetched
  (`IMAGERY_PREFETCH`, `earthd.py:103`); 3 workers (`earthd.py:217`), no preemption. Perf 3.1 measured
  L2 ≈ 300 ms and L4 ≈ 85 ms at 256 px (imagery mosaic). Three far builds in progress can hold back a
  class-0 tile for about 1 s.

## 2. Throughput math

### 2.1 Demand: tiles added per second [M]
Model: a level-L ring with outer radius r_out and inner radius r_in that moves at horizontal speed v
adds about 2v(r_out + r_in)/S_L² tiles per second (splits ahead plus merges behind). In the air the
ring radii are horizontal: r = sqrt((K·S)² − agl²) where K·S > agl, else 0. A climb or descent adds
about 2π·agl·|vz|/S_L² per ring boundary. Both simulations reproduce this model.

| layout | v (m/s) | tiles at a pose | adds/s | L-2 | L-1 | L0 | L1 | L2 | L3 | L>=4 |
|---|---|---|---|---|---|---|---|---|---|---|
| v1.3.1 (32 cells, L-2 exact 150 m, L-1 400 m) | 40 | 811 | 14.4 | 4.5 | 4.0 | 3.1 | 1.6 | 0.7 | 0.4 | 0.3 |
| | 90 | 811 | 33.4 | 10.4 | 9.1 | 6.8 | 4.0 | 1.6 | 0.9 | 0.7 |
| | 134 | 811 | **49.9** | 15.6 | 13.3 | 10.3 | 5.8 | 2.7 | 1.2 | 1.1 |
| v1.4 M1 (64 cells, same vertex density, no look-ahead) | 40 | 300 | 4.6 | - | 1.6 | 1.3 | 0.9 | 0.5 | 0.2 | 0.1 |
| | 90 | 300 | 10.6 | - | 3.6 | 3.0 | 2.0 | 1.1 | 0.4 | 0.5 |
| | 134 | 300 | **16.0** | - | 5.4 | 4.5 | 3.1 | 1.8 | 0.8 | 0.5 |
| M1 + M3 capsule, speed scale s = 1 | 134 | 327 | 16.0 | - | 5.5 | 4.5 | 3.2 | 1.5 | 0.7 | 0.6 |
| M1 + M3 capsule, s·v = 90 m/s | 40 / 67 / 90 / 134 | 318 / 333 / 312 / 282 | 4.5 / 7.6 / 10.7 / **13.4** | - | exact 1.6 / 2.7 / 3.7 / 4.7 | | | | | |
| M1 + M3 capsule, s·v = 60 m/s | 134 | 243 | 11.4 | - | exact 3.9 | 3.2 | 2.0 | 1.1 | 0.6 | 0.6 |
| M1 + M3 + M5, plane at 250 m/s, s = 1 | 300 m AGL | 309 | 16.3 (finest L0) | | | | | | | |
| | 1 km AGL | 315 | 9.2 (finest L1) | | | | | | | |
| | 3 km AGL | 250 | 3.2 (finest L2) | | | | | | | |
| | 10 km AGL | 220 | 0.7 (finest L4; square radius, 52 of them L9) | | | | | | | |

Notes:
- The "s·v" rows are the speed-scale controller of M3a (section 3.3) at the scale that equals the old
  fixed VCAP of 90 or 60 m/s; they reproduce the first version of this table within ±0.1/s.
- The flight rows replace the first version (7.5 / 3.3 / 0.8 tiles/s), which used an 80 km radius and
  scaled only the radii. With the cap applied to K as specified then, the plane at 1 km AGL saw L3
  (32 m vertices, 4 m/px) under it; the controller of M3a/M5 scales only as much as capacity requires.
  The 10 km row is recomputed with the disc and horizon cull of M5 when `test_demand.py` gets the M5
  case.
- **Objects.** Perf 1.4 gave ~372 objects for "one level coarser"; that emulation halved K at every
  level of the 32-cell layout and kept the v1.3 near radii, so it kept a 64 m ring. This spec drops
  L-2, uses NEAR_RADII {-1: 150, 0: 400} and the K' table of section 3.1, which gives 300 with no
  look-ahead and 282-333 with the capsule. Budgets use **330 steady, 350 with hysteresis**.
  `test_demand.py` (M0) pins these counts.

Look-ahead does not change the rate: the rate follows from the width of each ring perpendicular to the
motion. Look-ahead only adds slack: at 134 m/s every exact tile on the path is desired 2.4 s or more
(p5 2.6 s) before the car is over it, and 1.8 s or more at 250 m/s [M].

### 2.2 Capacity model, validated on today's data

```
capacity (tiles/s) = fps * b * (1 - heavyLoss) / c_eff(n)
c_eff(n) = Σ_kind share_kind · est_kind(n) + est.material + est.delete + est.matDelete
est_kind(n) = est_kind(n0) · (1 + α·(n − n0))       (n = live + old + deleting objects; R3)
heavyLoss = commits_per_s · L(b) / (fps · b)        (L(b) from R4, with the ramps in force)
```

200 mph drive, at its effective speed [V]:
- c_eff = 9.6 + 1.04 + 0.3 + ~0.05 ≈ 11 ms (at ~1100 objects);
- b = 2 ms; fps ≈ 65;
- heavyLoss = 64 ms per commit every 9.2 s = 64 / (9.2 × 65 × 2) ≈ 5 %.

The model gives 65 × 2 × 0.95 / 11 = **11.2/s against 11.4/s measured**.

### 2.3 v1.4 capacity
Assumptions:
- c_eff(330) ≈ **6 ms** [I]: 5.0 for a 64-cell textured spawn + 0.5 + 0.3 + 0.05. This is a planning
  value, not a measurement: a 64-cell .cdae is 348 KB (3.7x today's 94 KB; 57 B/vertex with u32
  indices, `cdae.py` `MESH_VECTOR_ELEM`), and scaling today's 1.9 ms .cdae + 1.7-2.8 ms DDS by bytes
  gives 9-10 ms. P8 decides (gate in section 3.1). The review model shows what happens between 6 and
  10 ms (section 2.4).
- c_eff(600) = c_eff(330) · 1.43 with α = 0.0016 (the state right after a rebase).
- M4 commits at 134 m/s: mean gap 1.9 s at heading 0°, 3.9 s at 37° [M, the real `follow.lua` with the
  512 table]; the heading-0° value is used. Loss per commit with the M3b ramps (down 0.25, up
  0.2 ms/frame): **L(b) = 4.5·b² + 5·b** = 17.6 ms at b = 1.5, 28 at 2, 55.5 at 3, 72.6 at 3.5.
- `base_e` and b come from the adaptive budget (M3b), which depends on probe P13.

| frame without streaming (`base_e`) | b = clamp(16.4 − base_e, 1.5, 3.5) | heavyLoss at 134 m/s | capacity at 60 fps, c_eff 6 ms | at c_eff 8 ms | at 10 ms |
|---|---|---|---|---|---|
| 15.0 ms (user's 4K today, `lastSplitCastersEnabled` on) | 1.5 | 10.3 % | **13.5/s** | 10.1 | 8.1 |
| 14.4 | 2.0 | 12.3 % | 17.5/s | 13.2 | 10.5 |
| 13.4 (with `lastSplitCastersEnabled` off, -1.6 ms) | 3.0 | 16.2 % | 25.1/s | 18.9 | 15.1 |

At 40 m/s commits come every ~8 s and heavyLoss is 2-4 %. In the air with follow off it is 0.

### 2.4 Margins at 134 m/s
The M3a controller sets the speed scale s so that predicted demand ≤ 0.8 · cap (cap = the mod's
measured capacity, smoothed over 10 s). The margin is therefore ≥ 1.25 by construction while s ≥ S_MIN
(0.3); what varies is the detail. Equivalent fixed cap (s·v) per row:

| case | cap (c_eff 6) | allowed demand | s·v equivalent | exact demand | class-0 margin |
|---|---|---|---|---|---|
| default (b = 2.0) | 17.5 | 14.0 | ~95 m/s | 4.7 | 3.7 |
| worst 4K (b = 1.5) | 13.5 | 10.8 | ~51 m/s | 3.8 | 3.6 |
| lastSplitCasters off (b = 3.0) | 25.1 | 20.1 | 134 (s = 1) | 5.5 | 4.6 |
| worst 4K, c_eff 10 | 8.1 | 6.5 | below S_MIN: s = 0.3 (40 m/s), demand ~9.5 [I] | 3.6 | 2.3 |
| v1.3.1 for comparison (67.6 m/s effective) | ~11 | - | - | - | demand/cap 0.44 |

What protects the ground under the car when demand still exceeds cap (the last row; review model,
straight run at 134 m/s, c_eff = 10 ms, b = 1.5, old VCAP-60 floor [M]):
- Without further rules, the exact tile was under the car in only **40 %** of frames, and the car sat
  on L3/L4 tiles for up to 22 s. Unsent groups merged into one big swap group (up to 64 adds, e.g. an
  L3 tile replaced by mixed L2..L-1 tiles); a group shows only when every add has loaded, and its side
  tiles (class 1 or 2) never got a turn behind the steady class 0/1 stream. The urgent rule loaded the
  exact tile but it stayed hidden.
- Giving every add the group's best class raised that only to 56 %.
- v1.4 therefore uses three rules together: (a) group class inheritance and import by group (M2);
  (b) one level of refinement per group near the corridor, ≤ 4 adds per reveal (M3a); (c) the
  controller with no speed floor (M3a). Integration run D134-c10 (section 3.4) must keep `exactMiss`
  at 0 with `BNGE_DRIVE_TEX_IMPORT_MS=10`.
- With c_eff ≤ 8 ms the review model already passed every ground scenario with exact ground 100 % of
  the time: 67/90/134 m/s straight, a 1 g circle at 134 m/s, 1.5 g at 67 m/s, S-curves, a U-turn
  after braking from 134, and a spin to 67 m/s reversed (queue ≤ 8, backlog ≤ 78, worst frame 33 ms,
  60.6-63.8 fps).

Merges behind the car are class 2 (M2 rule), so in a shortfall they wait and coalesce: children go
straight to the grandparent, which is one import instead of two. The finer tiles behind stay visible
meanwhile, so there is never a hole.

### 2.5 Latency budget of an exact tile at 134 m/s (2.4 s of slack)

| step | worst case | how it is bounded |
|---|---|---|
| pose interval | 0.25 s | 4 Hz above 30 m/s (M3a) |
| server select + ETA sort | 0.02 s | numpy over the to-do list |
| worker wait | ≤ 0.2 s | worker 0 serves classes 0-1 only (M2); a burst of 4 L-1 children at ~40 ms each [I; `bench_build.py` measures] |
| DEM and imagery | 0 when warm; never waits for imagery | capsule prefetch τ ≤ 10 s (M3a); on an imagery miss the tile is built with a texture resampled from the parent or a coarser zoom and retextured later (`far_retex`) |
| window wait | ≤ 2 / cap ≈ 0.15 s | prio 0 has 2 extra slots; a burst of 4 waits for 2 acks |
| token build-up | ≤ 4 tiles × 4 frames = 0.27 s | a 6 ms unit at b = 1.5 needs 4 frames of tokens; units inside the 1 s segment use the urgent path |
| group completion | included above | near the corridor a group has ≤ 4 adds, all class 0 (M2, M3a) |
| crossover | 0 near the car, else 0.5 s | near-car instant rule (M3b) |
| **total** | **≤ 1.4 s** | under the 2.4 s slack; a cold DEM fetch (0.3-2 s) is the one thing that can eat the rest, hence the prefetch |

### 2.6 Post-rebase reload
At 134 m/s rebases come every 112 s (15 km). After a rebase the whole new set (~280-300 tiles) must
load while the old set stays (it is exact after `farfield.transform`), so objects reach ~600.
- Review model, old VCAP-60 floor [M]: at c_eff 6 the backlog clears 74 s after the rebase; at c_eff
  8, 110 s after the rebase 171 of ~250 new tiles were still unshown and ~253 old tiles remained, so
  the next rebase started with 359 old tiles (~600 objects). The first version's "300 / 2.2 = 136 s"
  and its "reload ≤ 60 s" pass rule were inconsistent.
- v1.4 rule (M3a): for 90 s after a rebase, or until the reload is done, the controller holds ground
  demand ≤ 0.6 · cap, which leaves ≥ 0.4 · cap for the reload. Worst 4K with c_eff(330) = 6.2
  (c_eff(~450, the mean during the reload) ≈ 7.4 ms): cap ≈ 10.9/s, reload ≥ 4.4/s, 300 tiles in
  ≈ 69 s. At c_eff(330) = 8 it takes ≈ 89 s.
- Rebase deferral (M3b): the next rebase waits until the reload is done, up to 16 km from the origin
  (origin research: sub-pixel jitter up to 16 km), i.e. ≤ 7.5 s at 134 m/s.
- Old tiles of level ≥ 0 are sunk a little at the rebase (M3b) so old and new tiles never z-fight
  while both are shown.

## 3. Milestones

### 3.0 M0: test harness and baselines
**Problem.** The in-game harness cannot test anything speed-dependent (section 1.1): the car is reset
every step (velocity 0), steps are slower than nominal, and screenshots and resets make > 50 ms frames.
The demand table rests on a scratchpad script.

**Design (harness).**
- **GE-side per-frame driver** `beamngEarthDrive`, installed with the `newExtensionProxy` sink of
  origin research §6 (no mod file; uninstalled with `proxy:destroy()`). Each frame (`onPreRender`):
  - advance the arc length along the profile by `profile.speed(t) · dtSim`;
  - place the player with `veh:setClusterPosRelRot` (no reset) at the profile point and heading;
  - set the velocity with `veh:applyClusterVelocityScaleAdd(-1, 0, vx, vy, vz)`;
  - height: ground profiles use `castRayStatic` from 1000 m above plus the vehicle's clearance (a miss
    is logged as `fall` and the last height is kept); flight profiles use the profile altitude above
    the server's ground (`pose_reply.groundZ`, M5) or above the start height before M5;
  - all inputs stay zero; the camera stays on the player (as today).
  P0 verifies both calls (pose `vx`/`vy` equal the profile within 2 %, no reset events) before any
  other in-game run.
- **MCP only polls**: one snapshot per second at most (perfmon stats, `far.*`, `gov.*`, server
  status). Timing runs take no screenshots; a separate visual run (same profile) takes them. Perfmon
  tags the frames in which the harness itself did MCP work and the summary leaves them out.
- **Profiles** (`--profile file.json`): a list of {t or s, speed, heading, alt (AGL, optional), vz
  (optional)}; `--speed V --heading H --km D` builds a straight one.
- **New samples**: `far.exactMiss`, `far.underLevel`, `far.queued`, `far.waitingGroups`, `gov.cap`,
  `gov.target`, `gov.base_e`, `objects` (live + old + deleting), the server backlog (`status.backlog`,
  desired − shown), `follow.mode`, rebase and commit frame ms, `fall`.
- **Summary** gains: effective speed (km per wall second, and mean pose speed); **a run below 95 % of
  nominal fails**; exactMiss frames (overall, and excluding 2 s after each rebase); max queued; backlog
  slope (tiles/min, least squares); live max; estCdaeTex first-quarter vs last-quarter median; rebase
  reload time (rebase -> far_done); commit and rebase frame ms (separately from the frame histogram).

**Design (offline).**
- `server/tests/test_demand.py`: the [M] rows of table 2.1 (adds/s and tiles within ±10 %) for the
  v1.3.1 and M1 layouts; extended by M3a (capsule, controller) and M5 (flight).
- `server/tests/bench_build.py` (not part of unittest discovery): build time per level (L-1..L7) for
  64 cells with 256 and 512 px, warm (imagery and DEM cached) and cold (empty cache dirs, network),
  single worker. Output feeds the worker-wait row of table 2.5.

**Baselines (in-game, with the new driver, v1.3.1 code).** D40, D67 and D90 profiles of section 5.
They replace "fps ≥ 78" and the other v1.3.1 numbers in this spec. If D90 on v1.3.1 cannot hold
95 % of nominal speed (the frame rate collapses), the run is recorded as a failure with its effective
speed and that is the baseline.

**Probes.** P0, P1, P8 (+P10), P9, P13 (section 7).

**Rollback.** Only `status.backlog` (server) ships; the old `set_position` stepping stays as
`--step-mode mcp`.

### 3.1 M1: bigger tiles (64x64 cells at every level)
**Problem.**
- R1 and R3: 811 objects and 49.9 adds/s at 134 m/s.
- Each import got slower as objects accumulated (4.5 -> 11 ms).
- 2304 tris per tile means many small draw calls (perf 1.1).

**Design.** CELLS = 64 in mesh mode. Each level keeps its size, so its vertex spacing halves, and
selection stays one level coarser at the same distance:

| level | size | spacing | used where (32-cell v1.3 equivalent) | texture (default; P8 may change it) |
|---|---|---|---|---|
| L-1 (**exact**) | 128 m | 2 m = the physics lattice | within NEAR_RADII[-1] = 150 m (was L-2, 64 m) | 256 px (0.5 m/px; USGS is 1.9 m) |
| L0 | 256 m | 4 m | within 400 m (was L-1) | 256 px |
| L1 | 512 m | 8 m | to K(2)·1024 = 1536 m (was L0) | 256 px (2 m/px) |
| L>=2 | 1024 m+ | 16 m+ | K'(L) = K(L-1)/2 | 512 px (keeps today's texel density at distance) |

- K for 64 cells: K' = {1: 0.75 (400 m wins), 2: 1.5, 3: 1.5, >=4: 1.25}.
- NEAR_RADII = {-1: 150, 0: 400}.
- MESH_MIN_LEVEL = -1.
- `torque_split45` parity holds: L-1 origins are multiples of 128 m.
- `build_tile`'s level <= 0 path already handles a lattice step of 1 for L-1 (65² samples) and 2 for
  L0. Its 1 m error reference stays as is.
- Shape per tile: 8192 + 512 skirt tris, 4485 verts, **348 KB `.cdae`** [M, `build64.py`].
- `write_built` asserts `<= 8192` tris, which is the ProceduralMesh rule. Raise it to `<= 9000`:
  .cdae has no such cliff, and the 65k-vertex engine limit is far away.
- **Exact surface.** The L-1 vertices are the physics lattice with Torque diagonals. The engine's
  collision is bilinear per 2 m square (ARCHITECTURE.md, probe `p_diag`), so between vertices the mesh
  differs by |twist|/4 (median 0.4 cm, p99 3.9 cm, max 31 cm on a 145 m-relief block). This is the
  stated tolerance (Targets). A centre vertex per cell would cut it to |twist|/16, but it doubles the
  exact tile (16 384 + 512 tris, ~8.6k verts, ~700 KB) and the exact level is the most imported one;
  it is kept as an option for after v1.4 if P8 leaves room (the `write_built` limit would become
  ~17 000).
- Optional, behind probe P10 (run inside P8): drop tangents from the .cdae (16 of ~57 B/vertex; the
  material has no normal map), about 20 % smaller.
- **Server code takes a layout object, not module globals**: `Layout(cells, block)` (frozen dataclass
  with `k_table`, `near_radii`, `min_level`, `dem_zoom(lat, level)`, `tex_size(level)`) is created by
  `Server` and passed to `select`, `build_tile`, `zoom_for_level` and `heightmap`. Today
  `zoom_for_level` reads `CELLS` at call time (`farfield.py:272-274`), so a module setting would give
  anchors made before and after a change different DEM zooms, and in-process tests would depend on
  their order.
- Terrain mode (`--near-visual terrain`) is frozen at the v1.3.1 behaviour: Layout(32, 1024), L0
  cover logic. It is the legacy and rollback path.

**Gate (P8 before M1 ships).** P8 measures `cdaeTex256`, `cdaeTex512` (and `cdaeTex128`) for 64-cell
tiles at 300 and 600 live objects, cold and warm, and α.
1. If `cdaeTex512` > 12 ms, L≥2 keeps 256 px.
2. If `cdaeTex256` > 7.5 ms, the exact level uses 128 px (1 m/px, still finer than USGS 1.9 m).
3. With those choices, c_eff(330) must be ≤ **6.2 ms**: the worst-4K capacity 80.7/c_eff must be
   ≥ 1.15 × 11.4 (the demand at s·v = 60 m/s), and c_eff(600) ≤ 9.8 ms keeps the post-rebase reload
   ≤ 90 s (section 2.6).
4. If the gate fails, apply the P10 tangent drop and 128 px for L0 too, and re-measure. If it still
   fails, M1 ships anyway only if the D134-c10 integration run passes (`exactMiss` 0 at c_eff 10 ms);
   the controller then runs at lower detail on slow machines, which is logged.

**Protocol.**
- FORMAT 3 -> 4: 64-cell tiles, min level -1.
- `hello.cells` (int) is added under protocol 4; the `SERVER_TO_MOD` table in
  `test_protocol_agreement.py` lists it (the table is exact).
- `far_tile.tex` (int, texture px) so the mod can pick the governor kind (`cdaeTex128/256/512`).

**Data and files.**
- `server/farfield.py`: `Layout`; `K_TABLE[cells]`, `NEAR_RADII[cells]`, `MESH_MIN_LEVEL[cells]`;
  `zoom_for_level(layout, lat, level)`; the `write_built` assert.
- `server/heightmap.py`: functions take `layout` (block size) instead of reading SIZE/HALF/VALID/GRID.
- `server/earthd.py`: `--cells 32|64` (default 64 in mesh mode); `FORMAT = 4`;
  `Server.layout`; `--tex 256,256,256,512` (per level from -1, last value repeats); `TILE_CACHE`
  6000 -> 2500; hello `cells`; far_tile `tex`.
- `mod/.../core.lua`: `FORMATS = {3, 4}`.
- `mod/.../crossover.lua`: `defaultErr` reads the cell count from `hello.cells` (default 32).
- `mod/.../governor.lua`: kinds `cdaeTex128/256/512` with priors from P8 (`cdaeTex` stays for
  FORMAT 3).
- `mod/.../farfield.lua`: the unit kind comes from `far_tile.tex`.

**Tests.**
- Server, `test_farfield`:
  - the 64-cell selection tiles the radius square exactly once;
  - vertex spacing at distance d equals v1.3.1's at 25 sample distances;
  - L-1 vertices equal the heightmap lattice with Torque diagonals;
  - an 8704-tri .cdae round-trips through `cdae.read`.
- Parametrised over Layout(32, 1024) and Layout(64, 512) (M4 adds the block part): `test_farfield`,
  `test_server`, `test_protocol_agreement`. No test mutates module state.
- `test_protocol_agreement`: FORMAT 4 on both sides; `hello.cells` and `far_tile.tex` in
  SERVER_TO_MOD; `crossover.defaultErr` agrees with the server for both cell counts.
- `test_demand.py` (from M0): the M1 rows.
- `test_integration_drive` (mesh):
  - cost model per kind and object count (section 3.4 Tests);
  - assertion (f) becomes: the tile under the player is L-1, and the mesh height at 200 random points
    under the player differs from the **bilinear** physics reference (heightmap samples) by p99 ≤ 5 cm
    and max ≤ the |twist|/4 bound;
  - 8704 tris per tile.
- luajit: `test_crossover` (defaultErr with 64); `test_governor` (kind from `tex`).
- modsim trace additions: none (no rule changes in the mod).

**In-game.**
- P8 first (gate above).
- Then D40 and D67 (section 5): fps ≥ the M0 baseline − 2; estCdaeTex last/first ≤ 1.2; p99 frame
  ≤ 25 ms.
- A pixel diff against v1.3.1 at the 3 fixed v13 camera spots: no visible loss of texel density
  (mean diff ≤ 3).

**Risks.**
- Bigger import spikes: one 5-8 ms unit makes a 20-23 ms frame; a 16 ms L≥2 unit would make a 31 ms
  frame (rule 1 of the gate prevents it).
- A 0.5 m/px exact texture is coarser than today's 0.25 m/px. USGS is 1.9 m, so nothing visible is
  lost; NAIP (0.6 m) later would want 256 px or more.
- Larger swap groups (4 adds) take up to 4 imports before a reveal. M2 fixes the ordering.

**Rollback.** `--cells 32` (server) gives exactly the v1.3.1 layout and FORMAT 3. The mod accepts
FORMAT 3 and 4.

### 3.2 M2: flow control, ETA priority, build capacity
**Problem.** R2: the queue reached 2041 and 1461 groups were waiting. R6: there is no notion of
urgency. R7: a near tile can wait behind far builds.

**Design.**
- **Window.**
  - Every `far_tile` (and `far_retex`, M3a) carries `seq`, a per-connection send counter.
  - `Connection.unacked: {seq: (key, send_time)}`.
  - A built tile is sent only while `len(unacked) < W` (W = `FAR_WINDOW` = 6), or while
    `len(unacked) < W + 2` if its class is 0.
  - The mod acks by seq on import (loaded hidden, or failed), not on reveal, so swap groups larger
    than W still complete.
  - `far_remove` of a key with an unacked send frees that seq's slot. A re-sent key gets a new seq, so
    a late ack for the old copy (`farfield.lua:507-508`, "the newer one wins") frees only the old
    slot: the window can never grow past W + 2.
  - `commit_anchor` clears `unacked`.
  - An ack missing for 10 s frees the slot with a warning, so a lost ack cannot stall the stream.
- **Ready pool.**
  - `Connection.ready: {key: (Tile, TileInfo)}` holds built but unsent tiles.
  - Workers build ahead in priority order up to `W + 2·tile_workers` tiles beyond `unacked`.
  - Each time a slot frees, the sender takes the ready tile with the lowest priority key.
  - A tile that left the desired set stays in the server cache and is never sent: this is the
    coalescing.
- **Reserved worker.** Worker 0 takes only class 0 and 1 builds; workers 1-2 take any class, best
  first. A far build in progress therefore never delays a class-0 tile by more than the class-0/1
  builds ahead of it.
- **ETA.**
  - `eta(t) = min over τ in {0, 0.5, ..., 20} s of [τ + dist(bbox(t), p + v·τ) / V_LAT]`, with
    V_LAT = 30 m/s, vectorised with numpy over the to-do list in `update_far`.
  - class 0: exact-level tiles with eta < 3 s, or the tile containing p.
  - class 1: eta < 10 s, except behind tiles (below).
  - class 2: the rest. **Behind rule**: when |v| > 10 m/s, a tile whose centre is behind the car
    (dot(c − p, v) < 0) and that does not contain p is class 2. Without it, a merge parent 84-225 m
    behind got eta = d/30 = 2.8-7.5 s and class 1: 19-22 % of class-1 entries were behind the car
    [M].
  - **Group class**: every add of a swap group gets the group's best (lowest) class, so the side
    tiles of a group that reveals the exact tile are not starved.
  - Priority key: `(class, started, eta, level, key)`; `started` = the tile's group is partly sent,
    which completes groups inside a class.
  - In terrain mode the gate L0 tiles stay as class -1 (sent as 0).
  - Imagery prefetch (`IMAGERY_PREFETCH`) follows the same order.
- **Mod.**
  - `far_tile.prio` and `seq` are stored on the instance.
  - `peekImport` takes the minimum of `(prio, groupSeq, seq)`, where `groupSeq` is the lowest seq of
    the tile's group, so the mod imports a group's adds together (import by group); the queue holds at
    most W + 2 entries, so the scan is trivial.
  - `farfield` collects acked seqs and `core.lua` sends one `far_ack` per frame when the list is
    non-empty.

**Protocol 5.**
- `hello.protocol = 5`, plus `hello.farWindow` (int, informational).
- `far_tile.prio` (int 0..2), `far_tile.seq` (int).
- New mod -> server message `far_ack {anchorId, loaded: [seq], failed: [seq]}`.

**Data and files.**
- `server/earthd.py`:
  - `PROTOCOL = 5`, `FAR_WINDOW`;
  - `Connection.__init__` (`unacked`, `ready`, `send_seq`);
  - `dispatch` handles `far_ack`;
  - `_regroup`: `prio` becomes the class key, with group class;
  - `_next_tile`: build order, worker 0 restricted to classes 0-1;
  - `_stream`: the send gate and the ready pool;
  - `_retire`/`far_remove` free slots;
  - `commit_anchor` resets the window.
- New pure function `eta_keys(tiles, focus, vel)` in `server/farfield.py` (with the behind rule).
- `mod/.../farfield.lua`: `newInst` (prio, seq, groupSeq), `peekImport`, `M.update` step 4 (append
  to `acks`), `M.takeAcks()`.
- `mod/.../core.lua`: send `far_ack` after `farfield.update`; `PROTOCOL = 5`.

**Tests.**
- Server `test_server`:
  - a client that never acks receives at most W + 2 tiles;
  - acks release exactly that many;
  - a class-0 tile overtakes 20 built class-2 tiles;
  - `far_remove` frees a slot; a re-sent key followed by a late ack for the old seq leaves
    `len(unacked)` ≤ W + 2;
  - anchor switch; ack timeout; unknown or late acks are ignored;
  - worker 0 never runs a class-2 build.
- `test_farfield`: `eta_keys` orders on-path before lateral before behind; a stationary car is
  ordered by distance / 30; a tile 150 m behind at 134 m/s is class 2; a group's adds share the best
  class.
- `test_protocol_agreement`: `far_ack` in MOD_TO_SERVER; `prio` and `seq` in far_tile; the window
  constants.
- `test_integration_drive`: mod pending ≤ W + 2 at every frame; server backlog slope ≈ 0 over the
  drive.
- luajit `test_farfield`: import order by (prio, groupSeq, seq); acks contain loaded and failed seqs
  exactly once; groups larger than W complete.
- modsim: port the ack, seq, prio and window rules. **Trace additions** (`lua/farfield_trace.lua`):
  acks with seq, prio order, window full / late ack / re-sent key.

**In-game.** D90 (section 5):
- `queued` ≤ 8 at all times (it was 2041);
- waiting groups ≤ 10;
- live ≤ 1.2 × desired;
- estCdaeTex last/first ≤ 1.2 over 20 km.

**Risks.**
- The ack round trip limits throughput if W is too small. 6 tiles is 0.4-0.7 s of imports against a
  localhost round trip under 20 ms.
- Starving class 2 grows the live count behind the car. It is bounded by coalescing; the check is
  live ≤ 1.2 × desired at the end of D134.

**Rollback.** `--far-window 0` = unlimited (v1.3.1 behaviour); the mod's ack is then ignored.
`--prio distance` = v1.3.1 order.

### 3.3 M3a: server look-ahead, the demand controller, the exact corridor
**Problem.**
- R1 at 134 m/s even after M1 (16/s at full detail).
- R6: nothing guarantees exact ground under or ahead of the car.
- A fixed speed cap with a floor (first version: VCAP ≥ 60) cannot follow the machine: at c_eff 10 ms
  it still asked for 11.4 tiles/s against 9.1 [M], and it shrank K at altitude where no ground detail
  was needed.

**Design (server).**
- **Capsule distance.**
  - d = dist(bbox, polyline p + v·τ, τ = k·T/8, k = 0..8), where T = T_LA[level of the children]:
    2.0 s for children ≤ L0, 1.0 s otherwise.
  - It replaces the point distance in the split test, and the hysteresis uses the same d.
  - Above 30 m/s the mod sends poses at 4 Hz (`POSE_INTERVAL_FAST` = 0.25 s).
- **Demand controller (replaces VCAP).**
  - A speed scale s ∈ [S_MIN = 0.3, 1] multiplies K(L) for L ≤ 3 and NEAR_RADII[0]; radii[-1] never
    drops below 64 m, so the car's tile and its neighbours stay exact.
  - Predicted demand D(s) = Σ_L ring rate (section 2.1) with the scaled radii, horizontal speed and
    (M5) agl and vz. `test_demand.py` checks D(s) against the simulated rate within ±15 %.
  - s = the largest value with D(s) ≤ 0.8 · cap_s, where cap_s is the pose's `cap` smoothed with a
    10 s time constant. During the post-rebase reload (≤ 90 s, until the old set is gone) the
    target is 0.6 · cap_s (section 2.6).
  - Rate limit: s changes by at most 10 % per 5 s. A decrease applies to new splits only: the merge
    test uses s_hold = max(s over the last 30 s), so lowering s never triggers a burst of merges
    (the review saw 40-60 imports at once when VCAP went 93 -> 60 at 134 m/s, and a backlog of 69 when
    braking from 134 to 40 at c_eff 8 [M]).
  - With no `cap` in the pose (an M2 mod), s = 1 below 40 m/s and 40/|v| above, the conservative fixed
    rule.
- **Exact corridor.** The exact level is selected within radii[-1] of the capsule (T = 2 s), so exact
  tiles on the path are requested 2.4 s or more ahead at 134 m/s. ETA class 0 (M2) delivers them
  first.
- **One level of refinement per group near the corridor.** When a swap group's footprint is within
  NEAR_RADII[0] of the capsule, the server emits at most one level of change per group: a split into
  its 4 children (≤ 4 adds), or a merge of 4 children into their parent. A shown tile two or more
  levels coarser than desired is first replaced by its children, even if they are not in the desired
  set; the next update refines them. This keeps reveals near the car small (no 64-add groups) and
  bounds the instant pop under the car (M3b) to one level. Farther out, groups are formed as today.
  Cost: an intermediate tile is imported only when the selection jumps more than one level, which
  happens after a shortfall, a U-turn or a teleport.
- **Capsule prefetch (DEM and imagery).** For exact and L0 tiles along p + v·τ, τ ≤ 10 s, the server
  prefetches the heightmap-zoom DEM and the imagery tiles in a separate prefetch pool (2 threads),
  independent of the build queue. The existing `IMAGERY_PREFETCH` stays for the rest.
- **Never wait for imagery in an exact tile.** If a class-0/1 tile's imagery is not in the cache when
  its build starts, the tile is built with a texture resampled from the parent tile's texture or from
  the coarsest cached zoom, and the full imagery is fetched in the background. When it arrives the
  server sends `far_retex {anchorId, key, seq, tex, texture}`; the mod swaps the material's colour map
  (probe P8 times it as unit kind `retex`; fallback if P8 shows it does not work: re-send the tile as a
  class-2 replacement of itself).
- **Post-rebase reload reserve.** See section 2.6; the server knows the reload is running while any
  `old` tile is reported in the pose (`old` count, already in stats).

**Protocol 5.**
- `pose` gains `vz` (num), `cap` (num, tiles/s), `old` (int, old-anchor tiles still live).
- `hello` gains `exactLevel` (int: −1 for 64 cells, −2 for 32).
- New server -> mod message `far_retex {anchorId, key, seq, tex, texture}` (acked by seq like a tile).

**Data and files.**
- `server/farfield.py`: `select(layout, ..., vel=(0, 0), agl=0.0, lookahead=T_LA, scale=1.0,
  scale_hold=1.0)`, `switch_distance` with the scale, `demand_model(layout, v, agl, vz, scale)`,
  `limit_steps(groups, capsule)` (one-level rule).
- `server/earthd.py`: `on_pose` (vel, cap, old -> controller); `SpeedScale` controller class;
  `update_far` (passes vel, scale); prefetch pool; texture fallback in the build; `far_retex` sender.
- `server/imagery.py`: `resample_from(parent_texture | coarser zoom)`.
- `mod/.../core.lua`: pose interval and fields; `far_retex` dispatch.
- `mod/.../farfield.lua` + `satmat.lua`: `retex` unit (swap the colour map of the tile's material).

**Tests.**
- `test_demand.py`: the capsule rows of table 2.1 within ±10 %; D(s) within ±15 % of the simulated
  rate at 40/90/134 m/s and s ∈ {0.3, 0.5, 1}.
- `test_farfield`:
  - capsule: a tile 250 m ahead on the path is exact at 134 m/s, the same tile lateral at 250 m is
    not;
  - the scale never drops radii[-1] below 64;
  - hysteresis stays symmetric under capsule distance; s_hold prevents merges on a scale decrease;
  - `limit_steps`: near the capsule no group has more than 4 adds or changes more than one level.
- `test_server`: the controller holds D(s) ≤ 0.8 cap for cap ∈ {8, 13.5, 17.5, 25}; rate limit;
  reload reserve; a class-0 build with no imagery cached completes without a network call and is
  followed by a `far_retex`.
- `test_integration_drive` (see M3b for the drive cases).

**Rollback.** `--lookahead 0 --scale fixed` (server): point distance and the conservative fixed rule.
`--retex off`: exact tiles wait for imagery as in v1.3.1.

### 3.4 M3b: urgent import, the near-car rule, the adaptive budget (mod)
**Problem.**
- R6 on the mod side: the exact tile can arrive and still not be shown in time, and the C2 crossover
  moves it vertically under the car.
- The fixed 2 ms budget is wrong at both a 10 ms base (wasted) and a 15 ms base (fps below 60).
- After a teleport the world fills while the player can already drive (hole under the car for 0.2 s
  warm, 0.33 s with cold imagery, the whole world blank at first [M]).

**Design (mod).**
- **Urgent import.**
  - A queued prio-0 tile whose footprint (+20 m) meets the segment [p, p + v·1.0 s] may run
    `gov:tryUrgent(kind)`: one unit per frame, even without tokens.
  - Not allowed in heavy or quiet frames, **not once a pending heavy request has ramped b to 0**
    (otherwise ~5 urgent units/s would keep restarting the `QUIET_BEFORE` wait of the terrain commit,
    `governor.lua:210`, exactly when the block edge matters), and not on top of a unit larger than b in
    the same frame.
  - Tokens may then go negative, down to −2·maxUnit, so later frames pay it back.
- **No crossover under the car.**
  - `startGroup` runs a group instantly (C1) when any of its adds or removes meets the segment
    [p, p + v·0.75 s] + 20 m (`crossover.NEAR_CAR_INSTANT_S = 0.75`).
  - The pop is one level (the M3a one-level rule): coarse -> exact is the L0 tile's error at the car,
    bounded by its `TileInfo.err` (≤ 1 m by the build's error reference, typically cm to dm); L1 -> L0
    near the car happens only after a shortfall and is bounded by the L1 tile's err. `test_farfield`
    records the per-level bound on the test terrain.
- **Adaptive budget** (after probe P13).
  - The governor keeps `base_e` = median over 64 frames of (wall − k·frameSpent), where k =
    d(wall)/d(spent) from P13 (k = 1 until measured; at the user's 15 ms frame with CPU ~10 ms and GPU
    ~8.3 ms the main thread has slack, so k < 1 is likely, and vsync at 239 Hz quantises wall time).
  - With work queued: target = clamp(FRAME_GOAL_MS − base_e, 1.5, 3.5), FRAME_GOAL_MS = 16.4.
  - Without work: ramp down as today.
  - `beamngEarth_core.setFarBudget(ms)` pins the target (autoTarget off); `setFarBudget(0)` returns
    to auto.
- **Faster heavy ramps** (the commits get small in M4): RAMP_DOWN_HEAVY 0.1 -> 0.25 ms/frame; after a
  heavy slot, ramp up at 0.2 ms/frame. Loss per commit L(b) = 4.5·b² + 5·b (section 2.3).
- **cap.** Sent in the pose:
  `cap = fpsAvg · target · (1 − heavyLoss) / c_eff`, c_eff = the import-kind mix of the last 600
  imports weighted by their `est`, plus material, delete and matDelete.
  heavyLoss = Σ(target − b) / Σ target over the last 600 frames **that had work or were inside a
  heavy window** (from the ramp-down start to the end of the ramp-up). Idle frames do not count, so a
  car accelerating from rest does not report cap ≈ 0.
- **Metric `exactMiss`.**
  - Each frame, `farfield` finds the shown current-anchor tile containing (p.x, p.y). Only the previous
    tile and its neighbours are checked: O(1).
  - The frame counts as a miss if that tile is not the exact level, or is in a crossover with
    |off| > 1 cm. An old-anchor exact tile counts as exact.
  - Exposed in `stats()` along with `underLevel`.
- **Teleport hold.** After a teleport (`anchor_ready` purpose teleport, or a jump > 2 km within one
  frame), the player vehicle is frozen and the screen faded until the tile under the player and its 8
  neighbours are shown at the exact level and no class-0/1 tile is queued, or 10 s pass. The freeze and
  fade calls are verified by probe P14.
- **Old-tile sink at a rebase.** `farfield.transform` lowers each old tile of level L ≥ 0 by
  `OLD_SINK_FRAC · S_L` (0.00025: 6 cm at L0, 0.5 m at L3, 8 m at L7) so new tiles win the depth test
  where both are shown during the reload. Old exact (L-1) tiles are not sunk; they are replaced first
  (class 0). A level is used from about 1.5·S_L, so the sink is about 0.35 px at 4K (0.9 px for L0 at
  150 m) [I]. The visual run of D134 checks flat ground and water for z-fighting during the reload; if
  any is seen, the fraction doubles for L ≥ 1.
- **Rebase timing.** `rebase.PREFETCH_MARGIN` becomes max(300 m, 8 s · |v|) (at 134 m/s 1072 m,
  i.e. 8 s to survey, build the terrain and fetch the DEM; at 250 m/s 2 km). The next rebase is
  deferred while a reload is running, up to 16 km from the origin (section 2.6).

**Data and files.**
- `mod/.../governor.lua`: `base_e` history with k, `autoTarget`, `tryUrgent` (with the heavy rule),
  the ramp constants, `capacity()` with the work-frame heavyLoss and the kind mix.
- `mod/.../farfield.lua`: `startGroup` near-car rule, urgent path in step 4, `exactMiss`, old-tile
  sink in `transform`.
- `mod/.../crossover.lua`: `NEAR_CAR_INSTANT_S`.
- `mod/.../core.lua`: player pos/vel passed to `farfield.update`; teleport hold; `setFarBudget(0)`.
- `mod/.../rebase.lua`: `PREFETCH_MARGIN` by speed; deferral while reloading.

**Tests.**
- luajit:
  - `test_governor`: auto target from `base_e` (with k); `tryUrgent` once per frame and never in
    heavy or quiet frames; **no urgent once `heavyPending` has ramped b to 0** (the commit is granted
    within QUIET_BEFORE + 2 frames under a steady urgent stream); the negative-token floor; the new
    ramps; heavyLoss ignores idle frames (cap after 600 idle frames then work equals cap before);
  - `test_farfield`: near-car instant crossover; urgent import; `exactMiss` counting; old-tile sink;
  - `test_rebase`: prefetch margin by speed; deferral up to 16 km.
- `test_core_stubbed`: teleport hold releases on exact cover and on timeout.
- `test_integration_drive`, mesh, **real time (speed-up 1)** for every case at ≥ 90 m/s (the
  default 4x speed-up makes a 134 m/s drive a 536 m/s wall-time demand on the server). Cost model:
  c(kind, n) = prior(kind) · (1 + α·(n − 300)), `BNGE_DRIVE_ALPHA` (default 0.0016),
  `BNGE_DRIVE_TEX_IMPORT_MS` (the 256 px prior, default 6), `BNGE_DRIVE_COMMIT_MS` and
  `BNGE_DRIVE_REBASE_MS` per block size (1024: 46 and 71; 512: 18 and 44 until P2/P7 replace them),
  base 15 ms. Cases:
  - D134: 30 km, 2 rebases; exactMiss = 0 outside 2 s after a rebase; pending ≤ W + 2; live ≤ 400;
    no frame over b + maxUnit + one urgent unit; reload done before the next rebase;
  - **D134-c10**: the same with `BNGE_DRIVE_TEX_IMPORT_MS=10`; exactMiss = 0;
  - transients: accelerate 40 -> 134, brake to 40, U-turn, spin; exactMiss = 0, backlog back to < 20
    within 30 s;
  - TELEPORT: no frame with the player unfrozen over a hole.
- modsim **trace additions** (`lua/modsim_trace.lua`, `lua/farfield_trace.lua`): `tryUrgent` and
  negative tokens; urgent blocked by a pending heavy request; near-car instant swaps; `exactMiss`;
  `autoTarget`/`base_e` with k; heavyLoss over work frames.

**In-game (M3a + M3b together).**
- D134 (section 5): fps mean ≥ 60, frames > 50 ms = 0 outside commit and rebase frames, exactMiss = 0
  except ≤ 2 s after each rebase, pops = 0, reload done before the next rebase.
- D40 and D67: no regression against the M0 baseline (fps ≥ baseline − 2, p99 ≤ 25 ms).
- TELEPORT: no hole while unfrozen; unfrozen within 5 s warm, 10 s cold.

**Risks.**
- The controller coarsens visible detail at speed on slow machines (worst 4K: about the old VCAP 51
  at c_eff 6). Accepted at 300 mph and checked on screenshots of the visual run.
- Urgent units make 20 ms frames; at most about 5/s, and only when the corridor is late.
- Look-ahead on sharp turns requests tiles that are not needed: about 10 % extra at worst, and they
  coalesce away.

**Rollback.** Governor `autoTarget = false` through `beamngEarth_core.setFarBudget(2)`. Urgent and
near-car rules apply only to prio-0 tiles, so a server that sends no prio disables them.

### 3.5 M4: cheaper terrain-follow (512² block on a 128 m grid)
**Problem.** R4: 46-48 ms of commit work (60-65 ms frame) every ~540 m, and a 71 ms rebase.

**Prerequisite probes.**
- **P2 (extended)**: in a session with the live 1024² block, re-import 512² into it and back; time the
  first and the steady-state imports, with and without the layer map; check with `castRayStatic` that
  the collidable extent is [c−512, c+510] after the switch and that `setRenderEnabled(false)` survives.
  `updateGrid` takes 37 ms per 1024² (ARCHITECTURE.md), so most of a commit may be grid rebuild even
  with rendering off; P2 tells.
- **P7 (a)**: the timing wrapper of origin research (P7 code) around `terrain.load`,
  `farfield.transform`, `farfield.switchAnchor`, `camshift.shift`, `be:reloadCollision` and phase 1's
  `moveVehicles`, over 3 rebases. 1276 tiles × 0.006 ms explains only ~8 ms of the ~26 ms remainder.
  Phase 1 and phase 2 can land in the same frame (`rebaseLag` 0), so the wrapper records the frame
  number of each.
- **P7 (b)**: double-buffered terrain: a second hidden TerrainBlock imported ahead of time, then
  swapped (does the hidden block collide before `reloadCollision`?). If it works, a commit or a rebase
  becomes a ~2 ms swap plus `reloadCollision`, and the import moves to a heavy slot of its own ahead of
  time.
- **P11**: a commit without `reloadCollision` (does the car stay on a re-imported block?).

**Design.**
- N = 512 at 2 m: collidable [c−512, c+510], 1022 m wide.
- Centres are multiples of 128 m. The SW corner is then a multiple of 128 m, which is an even lattice
  index, so `torque_split45` parity holds.
- Follow table for size 512 (flat constants, section "Data and files"):

| constant | 1024² (v1.3) | 512² (v1.4) | 512² fast mode (|v| > 150 m/s) |
|---|---|---|---|
| GRID | 256 | 128 | 128 |
| EDGE_MARGIN, REACH | 600, 420 | 250, 260 | 90, 420 |
| LOOKAHEAD_S | 4 | 2 | 3 |
| prepare test point | p | p | p + v·0.75 s |
| PREPARE / COMMIT / HARD_COMMIT (Chebyshev from the centre) | 300 / 450 / 700 | 128 / 192 / 320 | 128 / 192 / 320 |

- Commit-time re-check: a ready pending block is discarded (and re-prepared) if
  cheb(p + v·2 s, pending) > PREPARE. Without it the 512 table gave commits 0.40 s apart at 134 m/s,
  heading 37° (two 33 ms frames) [M].
- Measured cadence [M, real `follow.lua`, before the re-check]: at 134 m/s mean commit gap 1.9 s at
  0°, 2.4 s at 20°, 3.9 s at 37°, minimum 0.40 s. `test_follow` asserts a minimum gap ≥ 0.9 s at
  134 m/s for headings 0-45° with the re-check. Section 2.3 uses 1.9 s.
- Speed limits on the ground [M]: the time from prepare to leaving the block is 2.4 s at 134 m/s. In
  fast mode, 200 m/s passes at 1.2 s heightmap latency (min edge margin 196 m at 0°); 250 m/s
  passes with warm latency (0.3 s: margin 214 m at 0°) but at 1.2 s fails at headings 0-10° (up to 29
  frames off the block; 20-45° pass). A single pending block per cycle bounds this. Hence the M5 heightmap-zoom DEM
  prefetch along the path (τ ≤ 30 s) on the ground at ≥ 100 m/s, and the stated target (≤ 200 m/s on
  the ground; 250 m/s needs a warm DEM).
- Commit cost [I]: ~11 ms fixed + 27 ns/sample gives ~18 ms (P2), and `reloadCollision` 0.4 ms. The
  frame becomes about 33 ms at a 15 ms base.
- **Rebase frame.** Work = 512² import (~18 ms) + the remainder P7(a) explains (~26 ms today) +
  vehicles: ~44 ms of work, a ~59 ms frame. The ≤ 45 ms target needs either the double buffer of
  P7(b) (the import leaves the rebase frame) or P7(a) finding the remainder and cutting it to ≤ 10 ms.
  If neither works, the target is ≤ 60 ms, one frame per rebase (every 112 s at 134 m/s), reported
  separately.
- **Rebase table per block size** (`rebase.lua`): STALE_DIST 450 (1024) / **192** (512). Today a
  rebase could commit a block 449 m from the player, leaving 61 m (0.45 s at 134 m/s) before the car
  leaves the collidable area.
- **Stale anchors do not loop.** A prepared anchor whose terrain centre is farther than STALE_DIST is
  still committed if the player is inside its valid area with ≥ 150 m to every edge, and a follow
  prepare is issued at once; otherwise it is discarded and re-requested with its terrain at
  p + v·(measured anchor latency + 1 s). Today a cold `prepare_anchor` over 3 s at 250 m/s is
  discarded forever.
- With follow off (M5, in the air), a rebase does not apply the staleness check.
- The 1024² path stays available for terrain mode and as the rollback.
- **Gate**: if P2 measures a 512² import above 30 ms, M4 does not ship as is; P7(b) and P11 decide the
  alternative.

**Protocol.**
- `terrain.size` is already sent, and the mod picks the follow table from it.
- hello gains `blockSize` (int) so the mod can choose before the first terrain.

**Data and files.**
- `server/heightmap.py`: everything takes `layout.block` (no `configure`).
- `server/earthd.py`: `--block 512|1024` (default 512 in mesh mode); `FOLLOW_PREPARE`, `FOLLOW_LEAD`,
  `FOLLOW_REACH` from the layout; `predict_request`, `PREFETCH_START` (= PREPARE − 28 m);
  `ANCHOR_CENTRE_MAX` unchanged.
- `mod/.../lattice.lua`: `configure(size)` sets N, HALF, VALID_W, COVER_W, GRID.
- `mod/.../follow.lua`: flat constants `PREPARE_DIST_512 = 128`, `COMMIT_DIST_512 = 192`,
  `HARD_COMMIT_DIST_512 = 320`, `EDGE_MARGIN_512 = 250`, `LOOKAHEAD_S_512 = 2`, `GRID_512 = 128`,
  `FAST_V = 150`, `EDGE_MARGIN_FAST = 90`, `LOOKAHEAD_FAST_S = 3`, `PREP_AHEAD_FAST_S = 0.75`, and the
  `_1024` set; `follow.configure(size)` sets the active `M.*` values **and every derived local**
  (`REACH`, `SIZE`, `HALF`, `GRID`; today `follow.lua:29` captures `local REACH`, and `terrain.lua`
  and `follow.lua` copy `lattice.N` at load). This keeps `modsim.lua_consts` (`modsim.py:79-97`,
  `M.X = expr` and flat tables only) and `test_protocol_agreement.py:202-207` working.
- `mod/.../terrain.lua`: `LAYER_MAP` and `FLAT_HEIGHTMAP` per size; **`loadFlat` uses the session
  block size** (level start imports a 1024² flat map today, `terrain.lua:29-30, 124-127`,
  `core.lua:704`).
- `mod/.../core.lua`: `anchorTerrain` accepts the session block size (`core.lua:155` rejects any size
  other than `terrain.SIZE`); `lattice.configure` from `hello.blockSize` before anything else.
- `mod/.../rebase.lua`: `STALE_DIST_512`, `STALE_DIST_1024`; the stale-anchor rule.
- `tools/make_level_assets.py`: `beamngEarth_layer_512.png`, `beamngEarth_flat_512.png` (the layer map
  must match the heightmap size, `lattice.lua:214`).

**Tests.**
- Server `test_heightmap` (parametrised over the two layouts): 512² blocks share bit-identical
  samples across 128 m moves; parity of the SW corner; q/zBase rules unchanged.
- `test_protocol_agreement`: both follow tables equal on both sides (flat constants); `blockSize` in
  hello; STALE_DIST per size.
- `test_core_stubbed`: an `anchor_ready` with size 512 is accepted after `hello.blockSize = 512`;
  `loadFlat` imports the 512 flat map.
- `test_integration_drive`: assertion (a) for 512²; no late terrain at 134 m/s; the car never within
  150 m of a block edge; 200 m/s with 1.2 s heightmap latency in fast mode stays on the block; anchor
  latency 3 s at 250 m/s ends in a rebase (no loop).
- luajit `test_follow`: the 512 table (prepare/commit/hard-commit/discard at the 134 m/s and 40 m/s
  geometry); fast mode; the commit-time re-check; `configure` switches tables and derived locals;
  `test_rebase`: STALE_DIST per size and the stale-anchor rule.
- modsim **trace additions**: the 512 follow table, fast mode and `configure`; the stale-anchor rule.

**In-game.**
- P2, P7, P11 first.
- Then D134: every commit frame ≤ 40 ms; rebase frame per the rule above; frames > 50 ms = 0
  otherwise; the car never falls (the driver's `castRayStatic` hits at every frame).
- The fixed-camera pixel diff across a commit stays at v1.3 levels (mean ≤ 3.4); the block is
  invisible.

**Risks.**
- P2 shows that the fixed part of `importMaps` dominates (512² ≈ 1024²); see the gate.
- A car flung far, such as a crash at 134 m/s, could leave the block between commits. Mitigation: the
  hard commit at 320 m, plus the urgent commit in M5.

**Rollback.** `--block 1024` (server). The mod follows `hello.blockSize` and `terrain.size`.

**Implementation notes (built offline 2026-10-10, docs/ARCHITECTURE.md "v1.4 M4").**
- `--block` defaulted to 1024 until P2, P7 and P11 passed (`tools/m4_probes.py`, in-game 2026-10-10);
  since then the command line defaults to **512** in mesh mode (`resolve_block`; `Server()` keeps 1024).
  `hello.blockSize` is sent only with 512, so a 1024 session's messages are unchanged.
- The commit-time re-check as written above discarded nearly every block in the offline model (77 of
  78 commits at 134 m/s, 0.3 s latency) and took a 250 m/s car up to 98 m off the block at 1.2 s
  latency. It is implemented with a guard: it discards only while the player stays out of the 150 m
  edge band (Chebyshev 360 m from the centre) for longer than the measured heightmap latency
  (`terrain_ready` - `prepare_terrain`, 1 s until measured) + 0.5 s, never past the hard commit
  distance and not in fast mode. Result (real follow.lua under luajit): at 134 m/s, headings 0-45°,
  commits >= 2.6 s apart at 0.3 s latency, >= 166 m inside the edges at 0.3-1.2 s; 200 m/s at 1.2 s
  >= 216 m inside.
- Review (2026-10-10, offline, the real follow.lua with the latency of each request drawn from 0.3-1.2 s
  and the commit 0-0.15 s later in a heavy slot): two holes, both 512² only, fixed in follow.lua and
  the modsim port. (1) A ready block that is no better than the current one (typically prepared from
  ~130 m behind the centre, one grid step to the side of the way the car goes) was never committed
  and blocked every new request until it left the reach (260 m, fast mode 420 m: 250 / 90 m from
  the edge): 76-93 m from the edge at 134 m/s, and a car accelerating from 100 to 200 m/s left the
  block by up to 121 m. Such a block is now dropped when it would still be no better where the player
  reaches the hard commit distance (straight on), so the next frame prepares the target. (2) The
  re-check guard used the last measured latency, which says little about the next request: it now
  assumes at least LATENCY_S (1 s), and it never discards a block only to re-request the same
  centre. Result (`test_follow`): jittered latency, all headings: >= 171 m inside at 134 m/s, >= 178 m
  accelerating 100 -> 200 m/s; fixed latency: 134 m/s >= 199 m (0.3-1.2 s), commits >= 0.95 s apart at
  0.3 s (the guard re-prepares less at warm latency: ~1 commit per 2.4 s at 134 m/s in the model, vs
  §2.3's 1.9 s), 200 m/s at 1.2 s >= 216 m, 250 m/s at 0.3 s >= 254 m.
- The stale-anchor rule and the re-check apply to 512² only (1024² keeps v1.3.1's rules).

### 3.6 M5: altitude-aware LOD, physics follow in the air, far field to the horizon
**Problem.** Planes fly up to about 10 km at 250+ m/s:
- the ground-based LOD would stream exact tiles under a plane;
- terrain commits every 1.5 s are useless at altitude;
- a plane can fly into a ridge or dive into the ground where no physics block is;
- the 80 km radius and 100 km visibleDistance end long before the horizon, which is 357 km away at
  10 km altitude.

**Design (server).**
- **Ground height without blocking.** `on_pose` runs on the asyncio loop (`earthd.py:806`), and
  `dem.sample` blocks on network fetches with retries (`dem.py:90-100`, 20 s timeout). So ground
  heights come **only from cached data**: the finest shown tile containing the point
  (`TileInfo.grid` + `surface_at`), else the coarsest cached DEM zoom (computed in the executor at
  z ≤ 12, never fetched in `on_pose`). Unknown = null.
- **Clearance and time to impact.** Over τ = 0, 0.25, ..., 8 s:
  `h(τ) = z + vz·τ − ground(p + v·τ)`. `clearance` = min h(τ); `tti` = the first τ with h(τ) ≤ 0
  (null if none); `impact` = p + v·tti. Sent in `pose_reply`.
- **Path prefetch.** The heightmap-zoom DEM (and imagery for exact/L0 tiles) is prefetched along
  p + v·τ, τ ≤ 30 s, whenever agl < 3 km, and on the ground at ≥ 100 m/s.
- **3D capsule LOD.** For each τ sample, agl(τ) = max(0, h(τ)); d3 = min over τ of
  hypot(dist_xy(bbox, p + v·τ), agl(τ)). This is the split distance; with vz = 0 and agl = 0 it is the
  M3a capsule.
- **Exact level in the air.** Exact tiles are selected while min agl(τ) < max(60 m, 3 s · max(0, −vz)),
  i.e. at least 3 s before touchdown (the first version's fixed 60 m gave 0.36 s in the DESC profile),
  with hysteresis (off at 1.5× that), and never dropped below 150 m AGL while the horizontal speed is
  < 100 m/s (a car jumping off a 100 m cliff keeps them). For the exact level T_LA is 3 s when
  vz < −5 m/s.
- **Demand controller in 3D.** The ring model of section 2.1 with horizontal radii
  r_L = sqrt((K·S)² − agl²) and the vertical term; s scales K for L ≤ 3 only as far as demand
  ≤ 0.8 · cap requires. No |v|-based cap: at 1 km AGL and 250 m/s the unscaled demand (9.2/s, finest
  L1) fits the default machine, so the plane sees L1, not L3.
- **Radius: the real line-of-sight horizon** (user, 2026-10-10: "view distance as close to real life
  as possible"; moved forward as milestone **M1h**, see the table in section 0 - it does not depend on
  the flight follow modes and applies on the ground too).
  - Heights are measured from **sea level (the ellipsoid)**, not from the ground under the player:
    curvature drops a point by d²/2R' regardless of the local ground. With AGL, a player on Mount
    Whitney (eye 4417 m MSL, AGL 1.7 m) got 80 km; the real view is ~308 km (San Gorgonio, 3342 m) and
    ~300 km (Diablo Range), median over directions 194 km [M: scratchpad `viewshed.py`, DEM z7, refraction
    k = 0.13, R' = R/(1−k) = 7323 km].
  - Per-tile horizon test: a tile is kept only if its nearest point is within
    d_h = sqrt(2R'·h_eye) + sqrt(2R'·max(0, zmax_tile)), with h_eye and zmax_tile in metres above sea
    level (zmax from the tile's coarse grid, or a coarse regional max for tiles not built yet). This is
    exact for the earth's bulge; terrain in between can still hide a tile (no viewshed: the depth buffer
    handles occlusion, and occluded coarse tiles cost little).
  - RADIUS = clamp(sqrt(2R'·h_eye) + sqrt(2R'·zmax_region), 80 km, 1500 km), zmax_region = max height
    within RADIUS from a coarse (z5-z6) DEM pass, cached per anchor. Examples: Whitney summit ~480 km
    bound (actual ~308 km, the per-tile test trims the rest); Central Valley floor (h_eye ~110 m) with the
    Sierra (4.4 km) ~ 280 km; open ocean at sea level ~ 5 km + nothing; Everest-region extremes ~690 km.
  - Selection within a **disc** (not a square: a square put 49-64 L9 roots at 400 km with corners at
    566 km, past `visibleDistance` and the horizon, ~21 % of the area [M]).
  - Levels: MAX_LEVEL 10 (262 km tiles, 64 cells = 4 km vertex spacing, enough for a silhouette at
    300+ km). Textures for L >= 8: 128-256 px from EOX z5-z7 (a 256 px L9 tile is 512 m/px; at 300 km a
    pixel on screen is ~100 m, so the texture is never the limit). Count beyond 80 km: ~40-90 tiles,
    each one draw call; built once per anchor, rarely swapped (they change only with large moves).
  - Float32: tile origins at 700 km have a ULP of 6 cm; vertices are tile-relative: fine.
  - **Engine finding (in-game 2026-10-10, docs/research/view_distance/):** assigning
    `scenetree.theLevelInfo.visibleDistance` at runtime does NOTHING by itself: the engine keeps the
    level file's value (100 km) until `scenetree.theLevelInfo:postApply()` is called. With postApply,
    markers 200 / 400 / 800 / 1600 / 3200 km away render (crisp, haze-tinted, no depth artefacts) from
    10 km altitude; without it everything past ~100-150 km is cut. Fog density (4e-5) was not the cause.
    So every visibleDistance change must be followed by postApply (also today's 100 km assignment in
    core.lua activateWorld is a no-op beyond the level value).
  - Radius cap raised from 700 km to **1500 km** (user: planes see much farther): 10 km altitude ->
    ~360 km to the sea-level horizon, ~500 km to mountain tops; 20 km -> ~800 km; 1500 km covers eyes
    up to ~40 km. Above that the far field stays at 1500 km.
  - `visibleDistance` = RADIUS + 10 %, set at runtime (then postApply) when the radius changes (probe P12 checks cost,
    shadow cascade fit and depth artefacts with nearClip 0.1 at 300-700 km).
  - **Sky horizon = ground horizon** (user, 2026-10-10). The 0.39 sky is a physical atmosphere around a
    sphere: it places the camera at altitude camPos.z above a planet of `ScatterSky.atmoPlanetRadius`
    (shaders/common/sky/skyLutSkyP.hlsl:28, RenderSkyRayMarching.h.hlsl:456-495, which also clamps
    below-horizon view directions to the tangent), so its horizon already dips with height. In our
    frame z is the height above the anchor's tangent plane, i.e. ~ altitude (off by d²/2R: 17.7 m at the
    15 km rebase limit, a 0.002° dip error at 4 km altitude), and our tiles are curved with R = 6371 km.
    The running level has atmoPlanetRadius = 6360 km [V, in-game]: set it to 6371 (celestial.lua:392
    applyAtmosphere `planetRadiusKm`, or the field directly at level start) so both horizons use the same
    sphere. The visible mismatch today is the gap between the far field's 80 km edge and the sky's
    horizon (the sky shows through below the true horizon); the line-of-sight radius above removes it.
    Geometry has no refraction (the sky has none either), so the two agree; the horizon-cull test uses
    refraction only to be generous. Probe P12 adds: screenshot at 4.4 km (Whitney) and 10 km looking at
    the horizon, the terrain silhouette must meet the sky's horizon band with no sky-coloured gap.
  - Atmosphere: real visibility is haze-limited (typically 50-150 km, 300 km only on the clearest
    days). Add distance haze tuned so mountains at 150-300 km fade to faint silhouettes rather than
    stopping at a hard edge (`core_environment` fog/atmosphere settings; P12 also checks this).

**Design (mod).**
- **Follow modes** (`follow.decide(..., air)`, with `air = {agl, clearance, tti, impact}` from the
  latest `pose_reply`):
  - `ground`: agl ≤ 60 m and |vz| < 5 m/s: the M4 table.
  - `track`: tti < 8 s, or clearance < 400 m, or ground unknown: target = snap(impact) when tti < 8 s,
    else the fast-mode target; prepare when the target differs from the centre; commit when ready in a
    normal heavy slot, or with `requestHeavy(true)` (urgent) when tti ≤ 3 s or the player is outside
    the valid area with agl < 100 m.
  - `off`: otherwise (clearance ≥ 500 m and no impact within 8 s; hysteresis 400/500 m). No prepare,
    no commit; the block stays.
  - A plane at 600 m AGL flying into a ridge gets `track` from 8 s before impact even though agl never
    drops below 500 m (the CFIT case). A vertical dive at 250 m/s from 2 km gets `track` at 2 km
    (tti = 8 s), not at 400 m (1.6 s), with the DEM already prefetched below 3 km.
  - Cost: at 300 m AGL and 250 m/s, `track` makes about 54 commits in 120 s, ~13 % of the streaming
    budget [M]; it is in the heavyLoss term, and demand at that height leaves room.
- **Airborne rebases import a block** (`finishRebase` always does, `core.lua:258-265`), placed at the
  new anchor's terrain centre without the staleness check, so a later urgent descent has ground. They
  are excluded from "no commit above 500 m AGL" and counted separately.
- **Visible distance.** `LevelInfo.visibleDistance = radius + 20 km` from `pose_reply.radius` (with
  10 % hysteresis); `core.lua` `VISIBLE_DISTANCE` becomes the minimum. Fog at altitude through
  `core_environment` (`fogAtmosphereHeight`, `environment.lua:1262-1300`) if P12 says it is needed.

**Protocol 5.**
- New server -> mod message `pose_reply {anchorId, groundZ (num|null), clearance (num|null),
  tti (num|null), impact ([x, y]|null), radius (num)}`.
- The pose already has `z`; `vz` comes from M3a.

**Data and files.**
- `server/earthd.py`: `on_pose` (ground from cache, clearance, tti, radius; never awaits the
  network), `pose_reply`; path prefetch.
- `server/farfield.py`: `select(..., agl_path, radius)` (3D capsule, disc, horizon cull),
  `radius_for(agl)`, `ground_cached(point)`.
- `mod/.../core.lua`: handle `pose_reply`, visibleDistance, pass `air` to follow.
- `mod/.../follow.lua`: modes `ground`/`track`/`off`, urgent commit.
- `mod/.../sky.lua`: untouched unless P12 says otherwise.

**Tests.**
- Server: `radius_for` values; the disc and horizon cull (L9 root count at 10 km AGL); no exact tiles
  while agl(τ) ≥ the exact threshold, and exact tiles 3 s before a 167 m/s touchdown; the cliff jump
  keeps exact tiles; d3 selection counts at 300/1000/3000/10000 m match `test_demand.py` within
  ±10 %; `on_pose` with an empty DEM cache returns within 5 ms and sends `groundZ: null`; clearance and
  tti on a synthetic ridge.
- `test_protocol_agreement`: the new message; the AGL and mode constants on both sides.
- luajit `test_follow`: mode transitions and hysteresis; `track` targets the impact point; urgent
  commit when tti ≤ 3 s; no prepare in `off`; airborne rebase without the staleness check.
- `test_core_stubbed`: visibleDistance follows `pose_reply.radius` with hysteresis.
- `test_integration_drive`: CFIT (600 m AGL into rising ground), vertical dive from 2 km at 250 m/s
  with the DEM cold (+1, +2, +3 s fetch delay), and DESC; no fall-through (the review model fell
  through for 9 and 69 frames at +2 and +3 s with the first version's rule [M]).
- modsim **trace additions**: the agl/clearance/tti gate and the follow modes.

**In-game (flight profiles, section 5).** F300, F3000, F10000, CFIT, DIVE and DESC:
- fps ≥ 60;
- no terrain commit above 500 m AGL in `off` mode (airborne rebases and `track` commits are counted
  separately);
- the horizon is drawn to 350 km at 10 km (visual run);
- DESC and DIVE run on a **cold** DEM and imagery cache; after touchdown the car is on exact ground
  (exactMiss = 0 from touchdown) and never falls through.

**Risks.**
- visibleDistance may be clamped or expensive, or may change depth or cascade splits: probe P12. The
  fallback is to keep 100 km and fade with fog.
- A manoeuvre that creates an impact less than ~2 s ahead (a pull-down at very low height) can still
  outrun the block; `track` below 400 m clearance keeps the block near the plane to shorten this.

**Rollback.** `--altitude off`: agl is treated as 0, the radius is 80 km, and the follow gate is
disabled.

**Implementation notes, M1h "Radius" (built offline 2026-10-10, docs/ARCHITECTURE.md "v1.4 M1h").**
- Behind `earthd --horizon` (mesh mode only); **on by default in mesh mode since 2026-10-11** (`--no-horizon`), was off until P12 (extended, below);
  without it hello, status and the selection are unchanged (test_v131_default unchanged).
- Wire (additive under protocol 4, like M1/M4): `hello.horizon: true` and `status.radius` (m, every
  status) with `--horizon` only; `far_tile.level` up to 10. `pose_reply` stays M5: until then the radius
  rides on `status`, re-sent when it moves by > 2 %.
- Eye = the pose's camera z (else player z + 1.5 m) as a geodetic height in the pose's anchor frame
  (its h0 is sea level, so this adds the plane's d²/2R above the ellipsoid), quantised to
  max(10 m, 5 %). It survives rebases (it is frame-independent).
- zmax per anchor: one worker builds a pyramid of L6 cells (16 km) up to L10 over
  ±(min(1500 km, d(h_eye) + d(8900 m)) + 21 km), each cell the highest **DEM z6 pixel** touching it
  (block maxima of 8 x 8 px, never a sample that could miss a summit; z5 or coarser where z6 would
  need > 64 tiles); rebuilt bigger when a climbing eye needs more. A tile's zmax always comes from
  this pyramid (not from its built grid) so its selection never depends on whether it was built.
  Until the first pyramid exists the far field is the 80 km disc without a cull.
- RADIUS = clamp(d(h_eye) + d(zmax_region), 80 km, **1500 km**) with zmax_region = the highest L6
  cell above the eye's horizon (its nearest point within d(h_eye) + d(z)); the cap follows the
  "raised to 1500 km" item above (the task text said 700 km; one constant, `farfield.HORIZON_MAX`).
- The cull drops a node (and its subtree) when its nearest point is past d(h_eye) + d(zmax_node), but
  never within 80 km: the near field is today's tile for tile (tested along a 134 m/s drive, both
  layouts; demand 15.98 adds/s either way). Textures: 256 px at L8/L9, 128 px at L10.
- Offline numbers on the real DEM (z6, 64 cells): Whitney summit (eye 4417 m) radius 503 km,
  zmax 4217 m (z6 smooths the 4421 m summit), San Gorgonio's tile (306 km) kept, 83 tiles beyond
  80 km (379 in all vs 300 today), farthest kept tile 414 km; 10 km above Whitney 631 km, 97 beyond
  80 km; Central Valley floor (eye 110 m) 289 km, 49 beyond; open ocean (eye 2 m) 80 km, none beyond
  (296 tiles: the disc drops the square's corners). Selection 1-2.5 ms; pyramid 0.02-0.04 s from
  cached DEM tiles (0.9 s with z6 downloads).
- Mod: `horizon.lua` (pure target rule + LevelInfo / ScatterSky); `core.setHorizon(hello.horizon)`,
  `core.setFarRadius(status.radius)`: visibleDistance = max(100 km, 1.1 × radius) with 10 %
  hysteresis and postApply after every change; ScatterSky.atmoPlanetRadius = 6371 while horizon mode
  is on in an active world, the level's value restored at level end, on unload and with a server
  without horizon. Distance haze: a documented TODO in horizon.lua (core_environment.setFogDensity,
  setFogAtmosphereHeight, ScatterSky atmoMie*) for the lead to tune in P12.
- **P12 extended (before enabling):** with `--horizon`, at Whitney summit and at 10 km altitude:
  frame cost (fps, p50/p95, perfmon) with the real distant tiles shown (the original P12 had none
  beyond 80 km), live object count, far_done time and the L8-L10 import costs per kind; screenshots
  toward San Gorgonio / the Coast Ranges: the terrain silhouette meets the sky's horizon band with no
  sky-coloured gap; read back atmoPlanetRadius = 6371 and visibleDistance = 1.1 × radius after
  postApply; no depth or shadow artefacts at 500-650 km; then tune the haze.

### 3.7 M6: global far tiles in tile-local frames plus a disk cache (gated)
**Problem.**
- R5: each rebase rebuilds the whole set, about 300 tiles after M1.
- With the reload reserve (section 2.6) this reload ends before the next rebase on every machine that
  passes the M1 gate, but it costs 40 % of capacity for up to 90 s every 112 s at 134 m/s, i.e. lower
  detail at speed.
- There is no cache across sessions.

**Gate.**
- Ship M6 if, after M5, D134 shows any of:
  - a post-rebase reload (rebase -> far_done) > 90 s, or not done before the next rebase;
  - the controller at s = S_MIN for > 10 s during a reload;
  - fps < 60 for > 5 s after a rebase.
- Or if v1.6 (roads) needs the disk cache.
- Otherwise it moves to v1.5.

**Design.**
- **Index.**
  - Levels of 2048 m and up (L3+ in the 64-cell layout, 167 of 300 tiles at a pose [M]) use a
    cube-sphere quadtree: S2 face f, level z, i, j, with the quadratic projection.
  - Global level z is chosen so the edge is within 0.7-1.4× of 256·2^L.
  - Selection uses each tile's real size, so the K rules carry over.
  - Key: `g<f>_<z>_<i>_<j>`.
- **Frames.** Geometry and texture are written in the tile's own ENU frame at its centre (float32 ≤ 66
  km). The message carries `frame {lat, lon, h}`, and the mod computes tile -> anchor with geodesy
  (as `Anchor:transformTo`) and places the tile with setPosRot.
- **Detail UVs.** UV1 (the detail map) is in tile-frame metres / DETAIL_TILE for global tiles and in
  anchor-frame metres for anchor tiles, as today. The detail pattern therefore jumps at tile-frame
  boundaries; global tiles start at 2048 m (L3), where the detail map has faded out (≤ 2 km), so the
  jump is invisible [I; checked in the seam screenshots].
- **Seam.**
  - A refined global tile P of the finest global level is replaced by anchor tiles: every anchor
    quadtree node of L2 that intersects quad(P) (straight edges in the anchor frame, because the map
    is rigid), clipped to quad(P).
  - Clipping is per triangle against 4 half-planes (Sutherland-Hodgman). A clip vertex takes its
    height from the exact triangle it cuts, so clipped exact pieces stay physics-exact.
  - Pieces are keyed `<L>_<i>_<j>_c<f>_<z>_<i>_<j>`; their children inherit the clip, and only nodes
    that cross an edge are clipped. **Keys never contain `|`** (it breaks `SHAPE_RE` and the
    material-name rule, and is risky in VFS file names).
  - Shape regex for protocol 5 with M6:
    `^/temp/beamngEarth/[^/]+/far_\d+_(-?\d+_-?\d+_-?\d+(_c\d_\d+_\d+_\d+)?|g\d_\d+_\d+_\d+)\.cdae$`
    (session dir, anchor id, then an anchor key with an optional clip suffix, or a global key).
    Material names follow the same key: `bngEarthSat_<key>` with only `[A-Za-z0-9_-]`.
  - The swap group "P <-> its pieces" has one footprint, so the hole rules hold. Cracks along clip
    edges are covered by skirts on both sides, as at every LOD edge today.
- **Rebase.**
  - Global keys survive `commit_anchor`: the server keeps them in `shown`; the mod keeps them in `live`
    and re-places them with `xf` as today.
  - Only anchor keys (L ≤ 2 and the pieces, about 133 tiles) become `old`.
- **Disk cache.**
  - `~/.cache/beamng-earth/tiles/<build hash>/<gkey>.{cdae,dds}`, where the build hash covers every
    build parameter: FORMAT, the imagery source chain, texture size per level, tone mapping, cells,
    the DEM zoom rule and DEM source, skirt rule, and the cdae writer version. Hard-linked into the
    session dir (copied if on another filesystem).
  - Material name `bngEarthSat_<gkey>`.
  - LRU limit 4 GB.

**Protocol 5.**
- `far_tile.frame {lat, lon, h}` (optional; absent = anchor frame).
- `far_tile.poly` (optional: the footprint corners in the anchor frame, for the mod's AABB).
- hello gains `globalMinSize`.

**Data and files.**
- New `server/globaltiles.py` (S2 index, quad corners, tile frames).
- `server/farfield.py`: `select_global`, `clip_tile`, `build_tile(frame=tile frame)`.
- `server/earthd.py`: `commit_anchor` keeps global keys; the cache, `tile_name`, `sat_material`.
- `mod/.../farfield.lua`: `newInst` (frame -> transform, poly AABB); `switchAnchor` keeps keys with a
  `g` prefix in `live`.
- `mod/.../geodesy.lua`: tile-frame transform.

**Tests.**
- Server: global tiles tile the sphere at faces and corners with no gaps or overlaps (area sum);
  clipped pieces plus the global neighbours cover the radius exactly once (polygon area); clipped
  exact pieces equal physics heights at clip vertices; a cached tile is byte-identical across
  sessions; keys are stable across anchors; changing any build parameter changes the build hash.
- `test_protocol_agreement`: the M6 shape regex and material-name rule on generated keys.
- luajit: global tiles survive switchAnchor (no `old`, one transform applied).
- Integration: the rebase reload sends ≤ 150 tiles.

**In-game.**
- D134 rebase reload ≤ 20 s.
- No seam visible at the L2/L3 boundary in screenshots at 3 fixed spots.
- A second session at the same place loads with 0 server builds for global tiles.

**Risks.** Clipping complexity (the biggest code item in v1.4), seam artefacts, and S2 size variation
(up to about 2x across a face) making LOD uneven.

**Rollback.** `--global off` (the default until the gate passes).

## 4. Protocol summary (protocol 5, FORMAT 4)

| direction | message | change | milestone |
|---|---|---|---|
| S->M | hello | `cells` int (M1, additive under protocol 4); `farWindow` int (M2); `exactLevel` int (M3a); `blockSize` int (M4); `horizon` true, opt (M1h); `globalMinSize` int, opt (M6) | M1-M6 |
| S->M | far_tile | `tex` int (M1); `prio` int 0..2, `seq` int (M2); `level` up to 10 (M1h); `frame` {lat, lon, h} opt, `poly` [[x, y]...] opt (M6) | M1, M2, M1h, M6 |
| S->M | far_retex | new: `anchorId` int, `key` str, `seq` int, `tex` int, `texture` str | M3a |
| M->S | far_ack | new: `anchorId` int, `loaded` [int seq], `failed` [int seq] (an empty Lua table may encode as {}) | M2 |
| M->S | pose | `vz` num, `cap` num, `old` int | M3a |
| S->M | pose_reply | new: `anchorId` int, `groundZ` num/null, `clearance` num/null, `tti` num/null, `impact` [x, y]/null, `radius` num | M5 |
| S->M | status | `backlog` int (desired − shown, current anchor), alongside `text`; `radius` num, opt (M1h: the far-field radius with `--horizon`, until `pose_reply` carries it) | M0, M1h |
| S->M | terrain_ready / anchor_ready.terrain | `size` 512 (already a field) | M4 |

`test_protocol_agreement.py` tables (MOD_TO_SERVER, SERVER_TO_MOD) are exact and are extended in the
milestone that adds each field. A v4 server answers a v5 mod with the existing mismatch status; there
is no mixed mode. `SHAPE_RE` already allows levels down to -2 and needs no change until M6.

## 5. In-game verification (lead, only while the user is not playing)

Harness: section 3.0 (GE-side driver, MCP polling ≤ 1 Hz, no screenshots in timing runs, perfmon
harness tags, effective-speed check). Every timing profile has a separate visual run that takes the
timeline screenshots (every 20 s) and is not used for frame statistics.

| profile | route | pass |
|---|---|---|
| D40 | 40 m/s, 20 km, heading 37°, 1 rebase | M0: baseline. Later: fps ≥ baseline − 2, p99 ≤ 25 ms, exactMiss 0, pops 0 |
| D67 | 67 m/s (150 mph), 20 km | M0: baseline (the "200 mph" drive at its real speed). Later: fps ≥ 60, frames > 50 ms = 0 outside commit/rebase frames |
| D90 | 90 m/s, 20 km | fps ≥ 60, frames > 50 ms = 0 outside commit/rebase frames, max queued ≤ 8, backlog slope ≤ 1/min, estCdaeTex last/first ≤ 1.2 |
| D134 | 134 m/s, 30 km, 2 rebases | as D90, plus exactMiss = 0 (excluding ≤ 2 s after each rebase), commit frame ≤ 40 ms (M4), rebase frame per section 3.5, reload done before the next rebase and ≤ 90 s (≤ 20 s with M6), live ≤ 400 |
| TELEPORT | 5 teleports 50-500 km apart, warm and cold cache | no hole while the player is unfrozen; unfrozen ≤ 5 s warm, ≤ 10 s cold |
| F300 / F3000 / F10000 | 250 m/s at 300 m / 3 km / 10 km AGL, 60 km | fps ≥ 60, no commit in `off` mode, frames > 50 ms = 0 outside counted rebase/track commits, horizon visual run at 10 km |
| CFIT | 250 m/s at 600 m AGL towards a ridge that rises above the flight level, cold cache | `track` ≥ 6 s before impact, block under the impact point at impact (castRayStatic hits) |
| DIVE | vertical dive at 250 m/s from 2 km, cold cache | castRayStatic hits under the car from 1 s before impact |
| DESC | 10 km -> ground over 60 s at 250 m/s, then 5 km at 80 m/s, cold cache | no fall-through, exactMiss 0 from touchdown |

Every run passes only at ≥ 95 % of nominal speed, and also reports failed = 0, materials == live
tiles at the end, and no `Could not open` in beamng.log.

## 6. Room for v1.5 and later (budgets, unit kinds)
- **Capacity share.**
  - At 134 m/s the controller gives the ground up to 80 % of cap (60 % during a reload); at ≤ 40 m/s
    the ground uses ~25 % of the default machine's 17.5/s.
  - Content layers (roads, buildings, forest) take what is left, by ETA: the ack/window/prio scheme of
    M2 is the template. Each layer gets its own window and seq space in `far_ack`-style messages, and
    the server picks the next item across layers by (class, eta). The controller's 0.8 becomes a
    shared budget: ground first, then content, each with its own speed scale.
  - Ground class 0 always wins.
- **Unit kinds.**
  - The governor keys estimates by kind (`cdaeTex128/256/512`, `retex`, `material`, ...).
  - New kinds keep the "life cost" accounting (spawn + material + delete) and the object-count term
    so `cap` stays honest: road chunk ~2 ms, building chunk ~4 ms, forest batch ≤ 2 ms (perf 4.3).
  - The urgent path stays ground-only.
- **Object count.** Keep total streamed objects ≤ ~1 000 (R3; c grows ~0.16 % per object).
  - Ground is about 330 after M1 (up to ~600 during a reload, ~330 with M6), leaving about 400-700
    for content.
  - Use shared materials for content (perf 4.3); materials scale the same way (R3).
- **Physics extent.** The 512² block is ±511 m, and the car can be up to 320 m off-centre (hard
  commit), so collidable ground extends at least ~190 m behind the player and ~700 m ahead at
  134 m/s; sideways at least 190 m. AI traffic and collidable content must stay within these limits
  per direction (noted for v1.8).
- **Frame.** FRAME_GOAL_MS 16.4 covers streaming only. GPU-heavy layers must use the adaptive-radius
  controller in perf 4.3 (`$fps::gpuTime`).

## 7. Probes (GE Lua via MCP, only while the user is not playing)

| id | what | before | decides |
|---|---|---|---|
| P0 | The GE-side driver: `setClusterPosRelRot` + `applyClusterVelocityScaleAdd(-1, 0, vx, vy, vz)` each frame keeps the pose velocity within 2 % of the profile, no reset events, ≥ 95 % of nominal speed at 134 m/s on v1.3.1 | M0 baselines | the harness |
| P1 | Perf 1.5 frame A/B (lastSplitCasters, shared material, castShadows per level) | M3b | the b column of 2.3 |
| P13 | Busy-wait 0/1/2/4/6 ms in `onUpdate` (probe sink) at the 4K desert spot, 10 s each, nothing streaming; record wall p50/p99 and fps; fit k = d(wall)/d(spent) | M3b | `base_e = wall − k·spent`; the b column of 2.3 |
| P8 | Spawn time of a 64-cell .cdae with 128/256/512 px DDS, cold and warm, at 300 and 600 live objects (α); P10 inside it (a .cdae without tangents: import time, rendering and lighting/shadow look, since the engine may rebuild missing tangents at load); `retex` (swap a tile material's colour map) time and correctness | M1 | the M1 gate, texture sizes, governor priors, the `far_retex` path |
| P9 | Spawn cost vs live objects / materials / files in the session dir: create 1 500 dummy TSStatics, then 1 500 materials, then 10k files in the dir, timing a reference spawn after each step | M1 (informative) | R3 cause; whether to split the session dir |
| P14 | Teleport hold: freeze (`controller.setFreeze(1)` via `queueLuaCommand`) and a screen fade on the player, released cleanly | M3b | the teleport hold calls |
| P2 | Extended (section 3.5): 512² vs 1024² re-import into the live block and back, first and steady state, with and without the layer map; collidable extent via `castRayStatic`; `setRenderEnabled(false)` survives | M4 | M4 gate (≤ 30 ms) |
| P7 | (a) timing wrapper of origin research P7 over `finishRebase` and phase 1, with frame numbers; (b) double-buffered terrain (second hidden TerrainBlock, swap) | M4 | the rebase-frame target and design |
| P11 | Terrain commit without `reloadCollision` (does the car stay on a re-imported block?) | M4 | M4 margin; later content |
| P12 | `LevelInfo.visibleDistance` 400 km at runtime: frame cost, shadow (SDSM) cost and cascade fit, depth artefacts with `nearClip` 0.1 (`cameraUpdate.lua:180`) at 10 km and on the ground, fog at 10 km via `core_environment` `fogAtmosphereHeight`. Reversed depth is a compile flag (`BNG_USE_REVERSED_DEPTH_BUFFER`) that Lua cannot read, so P12 judges depth precision only by the artefacts | M5 | M5 radius and visibleDistance |

## Review notes

Engine review (E):
- **E1** (blocker, harness): accepted. Section 3.0 specifies the GE-side per-frame driver
  (`newExtensionProxy` sink, `setClusterPosRelRot`, `applyClusterVelocityScaleAdd`, height from
  `castRayStatic` or profile altitude), MCP polling ≤ 1 Hz, no screenshots in timing runs, perfmon
  harness tags, and the effective-speed summary with the 95 % rule; probe P0 verifies the calls. §1.1
  and §2.2 are restated at 67.6 m/s and a 9.2 s commit interval (model 11.2/s vs 11.4/s measured);
  the `--alt` "zero velocity" step is gone; M0 re-measures the v1.3.1 baselines and D40 now passes
  against that baseline instead of "fps ≥ 78".
- **E2** (imagery not warm, server capacity): accepted. R7 added; capsule prefetch of DEM and imagery
  τ ≤ 10 s in a separate pool (M3a); exact tiles never wait for imagery (parent/coarser texture, then
  `far_retex`); worker 0 reserved for classes 0-1 (M2); `bench_build.py` (M0); table 2.5 redone with
  worker wait, window wait for a burst of 4 and token build-up (≤ 1.4 s).
- **E3** (c_eff gate): accepted. M1 gate is c_eff(330) ≤ 6.2 ms (worst-4K margin ≥ 1.15 at the
  s·v = 60 demand) and c_eff(600) ≤ 9.8 ms, from P8 at 300 and 600 objects; mitigations (128 px exact,
  L≥2 at 256 px, P10) come before M1 ships. The object-count term is in §1.2 (α), §2.2, §2.3 and the
  drive cost model.
- **E4** (adaptive budget assumption): accepted. Probe P13 before M3b; `base_e = wall − k·spent`.
- **E5** (rebase remainder): accepted. P7(a) is required before M4 and records frame numbers because
  phase 1 and 2 can share a frame (`rebaseLag` 0); the rebase-frame target is now conditional
  (≤ 45 ms with a P7 path, else ≤ 60 ms, reported separately) with the ~44 ms of work stated.
- **E6** (block size change unverified): accepted. P2 is extended as asked; `loadFlat` uses the
  session block size, `core.lua:155` is in M4's files, and `test_core_stubbed` covers size 512.
- **E7** (visible = physics contradicts p_diag): accepted, option 1. The target is stated as a
  tolerance (|twist|/4: p99 ≤ 5 cm, max ≤ 31 cm on the p_diag block) and integration assertion (f)
  compares against the bilinear reference. The centre-vertex option is deferred: it doubles the most
  imported tile (~700 KB), which works against the E3/S9 cost gate.
- **E8** (groundZ blocks the server; cold DEM in the air): accepted. Ground heights only from cached
  data, null when unknown (M5); heightmap-zoom DEM prefetched along the path (τ ≤ 30 s below 3 km AGL,
  and on the ground at ≥ 100 m/s); `PREFETCH_MARGIN` = max(300 m, 8 s·|v|) (M3b); DESC, DIVE and CFIT
  run on a cold cache.
- **E9** (integration drive cannot validate M3): accepted. Real time for ≥ 90 m/s cases;
  c(kind, n) with α; `BNGE_DRIVE_COMMIT_MS`/`REBASE_MS` per block size; D134-c10 case.
- **E10** (lua_consts cannot read nested tables): accepted. Flat constants (`PREPARE_DIST_512` ...);
  `configure()` updates every derived local.
- **E11** (configure mutates globals): accepted. `Layout(cells, block)` is passed through `Server`,
  `select`, `build_tile`, `zoom_for_level` and `heightmap`; tests are parametrised over (32, 1024) and
  (64, 512). The mod keeps `lattice.configure` (one session per process; luajit tests call it in
  setup).
- **E12** (acks keyed by tile key): accepted. `far_tile.seq`, acks by seq.
- **E13** (urgent delays the heavy slot): accepted. No `tryUrgent` once `heavyPending` has ramped b to
  0; `test_governor` case added.
- **E14** (heavyLoss counts idle frames; loss per b): accepted. Work and heavy-window frames only;
  L(b) = 4.5·b² + 5·b stated per b (17.6 / 28 / 55.5 / 72.6 ms) and used in table 2.3.
- **E15** (protocol drift): accepted. (a) `hello.cells` listed in §4 and in M1; (b) the no-op
  `SHAPE_RE` item removed; (c) `status.backlog` defined in §4 (M0); (d) M6 keys use `_c` suffixes,
  `|` is banned, and the M6 shape regex is written out.
- **E16** (console name): accepted. `setFarBudget(ms)`; `setFarBudget(0)` returns to auto.
- **E17** (demand not reproducible; 300 vs 372): accepted. `test_demand.py` moved to M0; the M1 rows
  were re-run (`demand_check.py`: 318/333/312/282 tiles, 4.5/7.6/10.7/13.4 adds/s at s·v = 90) and the
  300 vs 372 difference is explained in §2.1 (perf's emulation kept a 64 m ring).
- **E18** (test_modsim checks nothing new): accepted. Each milestone lists its trace additions (M2,
  M3b, M4, M5; none needed in M1 or M3a, which change only server rules).
- **E19** (airborne rebases import): accepted. They import (so an urgent descent has ground), are
  excluded from the "no commit above 500 m" rule and are counted separately.
- **E20** (P10, P12 too narrow): accepted. P10 runs inside P8 and times the import and checks lighting;
  P12 records SDSM cost and depth artefacts, notes that reversed depth cannot be read from Lua, and
  uses `core_environment` for `fogAtmosphereHeight`.
- **E21** (disk-cache key, UV1): accepted. The build hash covers every build parameter; UV1 is in the
  tile frame for global tiles and the seam is beyond the detail-map fade.

Speed review (S):
- **S1** (blocker, ground lost in a shortfall): accepted, all four parts. (a) group class inheritance
  and import by group (M2); (b) one level of refinement per group near the corridor, ≤ 4 adds (M3a);
  (c) the VCAP floor is removed; the controller keeps demand ≤ 0.8 cap (M3a); (d) the D134-c10
  integration run must keep exactMiss 0. §2.4 states the 40 % and 56 % results.
- **S2** (blocker, planes through terrain): accepted. Server clearance and time to impact over 8 s from
  cached grids (`pose_reply`); `track` mode when tti < 8 s or clearance < 400 m with the block at the
  impact point; DEM prefetch below 3 km AGL (wider than the 2 km asked, to cover a 167 m/s descent);
  CFIT and cold DIVE profiles and integration cases. The DESC vs "100 m/s safe" contradiction is gone
  (the limit is now the 8 s horizon, not a vertical speed).
- **S3** (EXACT_AGL too late): accepted. max(60 m, 3 s·−vz) with hysteresis; never dropped below
  150 m AGL under 100 m/s horizontal.
- **S4** (speed cap in the air, wrong flight rows): accepted. The |v| cap is replaced by the
  demand-budget controller with the 3D ring model; the flight rows of table 2.1 are replaced by the
  re-run (`flightdemand.py`: 309/315/250/220 tiles, 16.3/9.2/3.2/0.7 adds/s).
- **S5** (reload does not finish before the next rebase): partly accepted. Accepted: count old + new
  objects in the capacity model (α, c_eff(600)), defer the next rebase until the reload is done (up to
  16 km), and the D134 pass becomes "done before the next rebase, ≤ 90 s". Not accepted: putting M6 or
  "keep L≥3 old tiles" on the critical path. Instead the controller reserves 40 % of cap for the
  reload (§2.6): at c_eff(330) = 6.2 the reload ends in ≈ 69 s, at 8 ms in ≈ 89 s, both before the
  112 s rebase interval. The "keep old L≥3 tiles" variant needs the same seam handling as M6 (the old
  and new quadtrees are rotated against each other, so kept tiles would overlap or gap the new near
  set), so it is not cheaper than M6. M6's gate now trips on exactly the failure the review found.
- **S6** (merges behind are class 1): accepted. Behind rule in M2; §2.4 no longer quotes "ahead"
  margins.
- **S7** (pose_reply ground stalls the server): accepted, same fix as E8.
- **S8** (rebase/follow margins for 512²): accepted with changes from a re-run of the review's
  `follow.lua` test. STALE_DIST 192 for 512; PREFETCH_MARGIN max(300 m, 8 s·|v|) (8 s rather than the
  6 s suggested, to match E8); no staleness check with follow off; stale anchors no longer loop. A
  fast mode (|v| > 150 m/s: REACH 420, look-ahead 3 s, prepare test at p + v·0.75 s) passes 200 m/s at
  1.2 s latency (196 m margin at 0°); 250 m/s at 1.2 s still fails at headings 0-10° (one pending block per cycle bounds
  it), so the target is stated as ≤ 200 m/s on the ground, 250 m/s with a warm DEM, and the path
  prefetch makes the DEM warm. Tests for 1.2 s at 200 m/s and 3 s anchor latency at 250 m/s are in M4.
- **S9** (6 ms is a guess; one kind for all textures): accepted. Kinds `cdaeTex128/256/512` weighted
  by mix in `cap`; P8 measures each; L≥2 keeps 256 px above 12 ms, exact 128 px above 7.5 ms; urgent
  never on top of a unit larger than b.
- **S10** (irregular commit bursts): accepted. Commit-time re-check; the measured gaps (1.9-3.9 s,
  1.5 s at 250 m/s, 13 % at 300 m AGL) replace "every 2.5 s" in §2.3 and M4/M5.
- **S11** (rebases not invisible): accepted. P7 (both parts) before M4 with the conditional target;
  old tiles of L ≥ 0 are sunk at the rebase so old and new never z-fight.
- **S12** (pop bound): accepted. The near-car pop is one level (M3a one-level rule) and bounded by
  that tile's `TileInfo.err`; per-level bounds recorded in `test_farfield`.
- **S13** (teleport): accepted. Teleport hold (freeze and fade until the exact tile and neighbours
  are shown, 10 s cap), probe P14, TELEPORT profile and integration case.
- **S14** (scale-change bursts): accepted. Scale rate limit ≤ 10 % per 5 s, decreases for new splits
  only (s_hold), cap smoothed over 10 s.
- **S15** (square far radius): accepted. Disc selection and a geometric-horizon cull (M5).
- **S16** (physics extent note): accepted. §6 gives the extent per direction (≥ 190 m behind and
  sideways, ~700 m ahead).
