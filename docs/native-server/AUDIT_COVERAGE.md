# What the native world server can do today

Trees read, never written: `nh` = #2120, 7d546373 (2026-12-22, merge base with dev 8c09ea1d); `base` = dev c329067d.
Method: reading, text search, `git diff`. **I built and ran nothing.** Counts come from my scripts in `hc-work/`
(`tab.py`, `q.py`). "Claim" marks what repository texts say, "by reading" marks a defect I did not reproduce.

Short paths: WS = `native/world-server/src`, WH = `native/earthfast/world-host/src`, TR = `native/earthfast/transport/src`,
CW = `native/launcher/src/cached_world` (`CW.rs` is the file `cached_world.rs`). Dev paths without a folder are in `server/`;
`D:n` = `server/earthd.py:n`, `J:n` = `server/blockworker.py:n`.

## 1. In short

- **A real native server exists: no Python, one program, answers the game over protocol 4.** It covers one narrow mode: offline,
  cached elevation, raw terrain, no imagery. It is not a world server for players yet.
- The four folders named in the task are libraries. What really runs is decided by a fifth place, `native/launcher/src/cached_world*`
  (feature `cached-world`). Judged by the libraries alone, the coverage looks far larger than it is.

| Measured against dev | Handled | Partly | Absent |
|---|---:|---:|---:|
| 76 message kinds from the game | 2 | 7 | 67 (39 of them have a route name but no handler) |
| 101 message kinds to the game | 13 produced, most of them partial | see 2.2 | 88 |
| 26 worker job kinds | 0 | 1 (`build`) | 25 |

- The message **lists** agree: both trees have the same 76 / 101 names in `server/protocol_table.json`.
- What is written is good work and hard to redo: session leases, file tickets, anchors, bounded pools, exact heights, snow, gravity.
  Of the first plan, **W1 and parts of H3 are the steps that are furthest along**; F1b, W2, W6, H2, H2b, H5 are not started.
- **Take the native host as the owner of sessions (H3/H4) instead of a new `native/world/host`.** Keep the plan's proof method, drift
  guard and caches, none of which the native side has.
- Biggest gaps besides content: no download of any map or elevation data, no cache writes, no worker isolation, no memory watchdog,
  no RAM detection, and **no CI job tests any of these crates**.

## 2. Protocol

### 2.1 From the game (76)

| Message | Dev | Native | State |
|---|---|---|---|
| hello | D:11108 | WH/world.rs:221, welcome.rs:44 | **partial.** Lease, claimed sessions, stream negotiation, version notes, weather/gravity/snow replay work. Every stream is negotiated off (`available: Default::default()`, CW.rs:406), clouds and sea false. Optional fields are only sent if put in `extra`, and the launcher fills just `snow` (CW.rs:337): no wetPacks, memoryTier, credits, season, mapPort, startSettings, restartable, horizon and others. No update check |
| traffic_visuals | D:11093 | WH/world.rs:267 | **partial.** The flag is kept; no traffic exists behind it |
| terrain_release | D:11099 | WH/world.rs:272 | **complete** for the tickets it issues, including `unloaded` |
| pose | D:11340, 12626 | WH/world.rs:315, CW/backend.rs:124 | **partial.** Position, late poses after a rebase, gravity, weather, snow. No tile streams, far choice, sea, deck spans, ground ahead, warm-ahead |
| prepare_anchor | D:11308, 11971 | CW/backend.rs:145, WH/world/first.rs:84 | **partial.** First join, declared teleport, car back, rebase, map view. Undeclared far moves are refused (first.rs:105). Needs file tickets. Raw or map-only ground |
| commit_anchor | D:11332, 12408 | CW/backend.rs:187 | **partial.** Activates; no staged swap |
| prepare_terrain | D:11330, 12281 | CW/backend.rs:109, WH/world/follow.rs | **partial.** Follow blocks, provisional quality only, never refined |
| commit_terrain | D:11338, 12594 | CW/backend.rs:120 | **partial.** No `block_base` / ready set afterwards |
| ground | D:11410, 10463 | WH/lib.rs:276, ground.rs, workers.rs | **complete** in logic; answers only from cached elevation |

**Routed by name, no handler (39).** WS/host/requests.rs:43-88 lists them, `CW/backend.rs:188` (`_ => {}`) drops them. No reply and no log.
The same table in the source therefore must not be read as coverage. Dev line, then line in requests.rs:

terrain_patch D:11445/48, far_missing 11498/49, server_list 11310/50, map_tiles 11351/51, geocode 11353/52, air_traffic 11371/53,
debug_map 11373/54, cache_map 11375/55, area_plan 11377/56, area_add 11379/57, area_cmd 11381/58, preload_place 11383/59,
stations 11385/60, plants 11387/61, route 11398/62, where 11400/63, map_labels 11402/64, places 11404/65, towns 11406/66,
place_details 11408/67, map_focus 11412/69, random_place 11414/70, place_previews 11416/71, globe_req 11425/72,
space_clouds_req 11427/73, update_now 11418/74, addons_list 11429/75, addon_detail 11431/76, addon_install 11433/77,
addon_add 11435/78, addon_options 11437/79, addon_forget 11439/80, addon_run 11441/81, addon_applied 11443/82, cache 11447/83,
app_path 11463/84, report_context 11474/85, report_saved 11476/86, graphics 11529/87.

**No handler and no route (28), dropped the same way:** radio_setup D:11355, radio_ctl 11362, radio_cmd 11365, radio_list 11368, swap_done 11334,
memory 11449, server_restart 11453, report_send 11478, runtime_profiler 11465, perf_log 11485, perf_setup 11491, perf_summary 11493,
roads_reset 11500, world_reset 11495, gas_stations 11537, highway_signs 11505, direction_signs 11507, road_signs 11510,
german_junctions 11531, town_signs 11513, weather_audio 11518, snow_mode 11520, road_wear 11525, plant_geo 11389, share_hello 11312,
share_in 11326, share_group 11319, open_page 11420.

One contradiction: the native hello always announces `runtimeProfiler: 2` (WH/world/welcome.rs:54) but never answers `runtime_profiler`.

### 2.2 To the game (101)

Produced natively (13). "Partial" means a field or a case is missing, not that the format is wrong.

| Message | Dev | Native | State |
|---|---|---|---|
| hello | D:11129 | WH/world/welcome.rs:48 | partial, see above |
| status | D:10788 | WH/world/notices.rs:66 | partial: version and compatibility notes only |
| anchor_progress | D:11978 | WH/world/view.rs:12 | partial: start, no build steps |
| anchor_ready | D:12088, 12209 | WH/world/provisional.rs:295, prepare.rs:129 | partial: provisional block |
| anchor_error | D:12002, 12064 | view.rs:57, first.rs:368, prepare.rs:124, CW/backend.rs:33 | own error texts |
| terrain_ready | `earthfast/src/terrainready.rs:135` | WH/world/provisional.rs:284 | partial: provisional |
| terrain_error | terrainready.rs:52, 212 | WH/world/follow.rs:55 | own error texts |
| ground_result | D:10474-10495 | WH/ground.rs:118 | same shape and limits, by reading |
| gravity | gravity.py:728 | WH/world/gravity.rs:21 | WGS84, and EGM2008 if the converted files exist; does not fetch or convert them |
| weather | weather.py:196 | WH/weather/derive.rs:196 | opt-in, needs feature `weather-http` |
| snowstate | snow.py:170 | WH/weather/present.rs:170 | written; terrain and road skins are not repainted when it changes |
| snow | snow.py:404-444 | WH/weather/shared.rs:21 | as above |
| user_dir_mismatch | D:2200 | CW/profile.rs:79 | always `saved: false`, by design |

Absent (88), by group, with one dev place each:

- **Terrain and session:** terrain_ready_set (terrainready.rs:328), terrain_refresh D:13154, swap_begin 13148, swap_end 13173, swap_abort 13182,
  block_base 6265, terrain_patch 11664, tunnel_floor 12246, ground_ahead 13390, deck_spans deckspans.py:217, sea D:13634, catchup 230,
  load_progress (`host/msgs.rs:118`), credits, wet_packs D:2168.
- **Far field:** far_tile, far_swap, far_remove, far_done (`earthfast/src/host/msgs.rs:85, 91, 149, 157`), far_retex D:9154.
- **Tile streams:** roads_tile roads.py:17254, roads_skin 18260, roads_stage_deck 18143, roads_exact 18303, roads_drop 17997,
  roadpatch roadstate.py:180; veg, traffic, traffic_far, turbines, plants, bldfar, bldsky, brfar, bldpack, bldhz, each `_tile` and `_drop`
  (20 kinds, built from the kind name at vegetation.py:2754, 2807 and `host/trackers.rs:260`); navgraph navgraph.py:1521.
- **Map and place answers:** geocode_result D:10552, where_result 10157, places_result 10322, towns_result 10405, place_details_result 10447,
  stations_result 10589, plants_result 10609, map_labels_result 10244, map_tiles_ready 9695, cache_map_result 10648, debug_map_result 10625,
  globe globe.py:136, random_place_result D:10111, place_previews_ready 10106, route_result 9708, route_download 9778,
  area_plan_result 10675, areas 4336, space_clouds 11645, air_traffic_result airtraffic.py:308, server_list D:9885.
- **App and services:** update D:9906, update_status 9917, addons 9972, addon_detail 9986, addon_status 10001, addon_added 10029,
  addon_apply addons.py:769, app_paths D:14785, report_status 11483, report_context_done 10134, memory, server_restart 11457,
  cache cache.py:664, runtime_profiler runtimeprofiler.py:398, runtime_profiler_pong D:11473.
- **Sound and multiplayer:** radio_state radio.py:802, radio_list_result 845, audio_state liveaudio.py:123, share_info D:11315,
  share_out mpshare.py:291.

## 3. Server jobs

### 3.1 The 26 worker jobs

| Job | Dev | Native | State |
|---|---|---|---|
| build | J:1025 | WH/world/first_pool.rs:84, elevation/mirror/terrain.rs, WS/terrain/resident.rs:517 | **partial.** Raw heights, survey, Torque file, height image, materials from slope or cached WorldCover, tunnel holes only as a file feature. With pinned map tiles: flattening under roads from map tags alone (WH/elevation/mirror/terrain/roads.rs, road_tiles.rs:40). Missing: road plans and grading, lidar, OSM join, airports, sea and rivers, paint of roads, refinement, polar elevation, block cache |
| plan_first, plan_cell, late_plan | J:763, 740, 555 | road specs exist: WS/terrain/roads/specs.rs, layer.rs | absent as jobs; inputs for them partly written |
| terrain_patch | J:1570 | none | absent |
| stale_probe, retry_live | J:1040, 533 | none | absent |
| base_photo, far_paint, roadsurf_area | J:5116, 5561, 5097 | none | absent |
| far_tile, far_geometry, far_global_tile, far_global_geometry | J:5255, 4889, 5028, 4910 | only the zoom choice: WS/terrain/zoom.rs | absent |
| far_geo, far_buildings_tile, far_bridge_tile, skyline_tile | J:4816, 4548, 4587, 4567 | none | absent |
| roads_geo, roads_tile, prebuild_geo, prebuild_geo_skin | J:4036, 1583, 2942, 3011 | none | absent |
| signs_tile, veg_geo_many, traffic_geo, navgraph | J:1603, 1005, 4804, 1507 | none | absent |

### 3.2 Work of the server process

| Work | Dev | Native | State |
|---|---|---|---|
| Socket, frames, merging of poses | earthfast `host/`, D:10846 | TR/lib.rs, wire.rs, merge.rs | complete; differences in 5 |
| Reconnect leases, file tickets | D:11110 ff. | WH/leases.rs, WS/host/blockfiles.rs | complete |
| Session folders: marker, adoption, deletion of old ones | D:2222 ff. | WH/world/maintenance.rs:130, CW/files.rs | partial: marks and cleans its own files only; old sessions are not adopted or deleted (CW.rs:563) |
| Anchor numbers, retirement | D:1134, 12408 | WH/world/anchors.rs, WS/host/pruning.rs | complete |
| Elevation reading | dem.py:712, 2132 | WH/elevation/mirror*, native/elevation | partial: reads the kept mirror and originals with dev's fill and filters; no download, no writing, no polar source |
| Map data | mapdata.py, DuckDB | WH/map_archive.rs, map_layers.rs (9 layers), map_store.rs | partial: reads kept map tiles; the range reader takes a fetch function that nobody supplies. No Parquet, no OSM |
| Land cover | surface.py | WH/cover.rs, cover/npz.rs | partial: kept cells only |
| Weather | weather.py | WH/weather/*, CW/forecast.rs | current weather, wet roads, hourly winter written; see 5 |
| Snow packs | snowpack.py | WH/pack/* | reader and session decision written; texture windows (pack/field.rs, window.rs) are not enabled by the launcher |
| Gravity | gravity.py | WS/gravity/*, WH/world/gravity* | complete for existing files |
| Command line, settings | earthargs.py | WS/startup.rs, server_flags/* | complete table, checked before start |
| CPU split | cpupin.py | WS/placement.rs, cpu_split.rs, cpu_detection.rs | rules only: my search found no affinity or priority call |
| Memory tiers, watchdog | budget.py, memwatch.py | WS/membudget* | rules; caches are sized from them, nothing measures or acts. RAM is passed as unknown (`resolve(None, …)`, CW.rs:258), so without a player's own Max RAM a small machine gets the desktop sizes |
| Scheduler, late queue, warm board, worker watch, profiler | pools.py, latework, D:4787 ff. | WS/host/{queue,late,control,pool,profiler,profiler_rows}.rs | pure rules with tests; no caller in world-host or launcher |
| Supervisor, restart, starting the game | `launcher.py:968` (repository root) | launcher `service.rs`, CW/manual.rs, CW/direct.rs | written for this mode; restart code 85 is known (service.rs:23), path not followed by me |
| Map tile HTTP server, companion feed | maptiles.py, companionfeed.py | none | absent |
| Areas, preload, routing, search, updater, add-ons, telemetry, reports | D:3238, 4331, 9708-10727, 9900 | none | absent |
| Radio, live sound | radio.py, liveaudio.py | crates `native/radio`, `native/weathersynth` exist, not linked here | absent in the server |
| Multiplayer sharing | mpshare.py | none | absent |

## 4. Against the first plan

| Step | State | What is there, what is not |
|---|---|---|
| F0 audit, frozen reference | partly | this file; the exact Python/NumPy versions of the reference are not frozen here |
| F1a one handler as a native program | absent | `place_details` is only a route name. But what F1a had to prove (a native program without PyO3 that serves the game) is already shown |
| F1b relay in front of Python | **absent** | nothing in the native tree forwards a message to a Python server |
| F2 numbers, JSON, keys | partly | NumPy pairwise sums (WS/gravity/model.rs:317), `math.hypot` (model.rs:66 and again in ground-query), geodesy (WS/geodesy.rs). Copies again, not one source. No `repr` key text |
| F3 outside comparison | partly | session recorder (TR/record.rs), sessions over real sockets in tests. No player that compares two servers |
| F4 files, locks, packs, keys | partly | atomic publishing (WS/staging.rs), two npy/npz readers for fixed files, snow pack decision shared between processes. No xproc locks, revisit packs, block cache, code id |
| F5 HTTP | small part | one client for one weather host (CW/forecast.rs:14): proxy switched off (:23), Mozilla root list instead of the system's. The plan needs proxies and system certificates |
| F6 pictures | small part | PNG and lossless WebP for heights. No JPEG, lossy WebP, AVIF, TIFF |
| F7 Parquet | absent | the native side uses Overture's PMTiles instead (section 5) |
| **W1 elevation, block heights** | **mostly** | sampling, block coding, sliding window, ground points, lidar fill, surface filter, peaks. Missing: download and answer ledger, polar, Canada's regional corrections (raw tiles there are skipped, CW/layout.rs:235-248), sea carving, writing the mirror |
| W2 far field, imagery | absent | |
| W3 map data | partly | nine layers decoded from PMTiles; no other source |
| W4 road queries | partly | WS/terrain/roads* (9,787 lines with tests): widths, lanes, surfaces, levels, junctions, countries |
| W5 roads, plans, grading | small part | provisional flattening. Wall measurement and lane flow between cells are written but have no caller outside the crate |
| W6 scenery | absent | |
| W7 blocks | small part | the provisional block; graded block and base photo absent |
| H0 world work out of the loop | done by design | natively no world work runs on the session thread. It stays open for Python |
| H1 program started by the launcher | partly | the native launcher starts, checks and stops the native server; not the Python one behind a front |
| H2, H2b services | absent | |
| **H3 session state machine** | **partly, best part** | leases, tickets, anchors, handover, poses, negotiation, weather and snow per player. Missing: far stream, tile trackers, ready set, warm and late queues, staged swaps, 67 messages |
| H3b areas, preload, snow, sharing, traffic | snow only | |
| H4 change of owner | only for the offline mode | cannot run Python workers, so it cannot take over while W2-W7 are Python |
| H5 navgraph, traffic, share helper | absent | |

## 5. Where the designs differ, and which is better

| Topic | Native | Plan / dev | Better |
|---|---|---|---|
| Owner of sessions | One thread polls sockets and owns all state; two small traits, `Service` and `Backend` (WH/lib.rs:71, world.rs:101) | One actor, to be written new in `native/world/host` | **Native.** Same idea, already written and tested over sockets |
| File ownership | A ticket for each delivery; a path is deleted when the last game lets go (WS/host/blockfiles.rs); 128-bit lease tokens, 900 s grace | Port of dev's leases | **Native**, with one gap: see defect 3 |
| Work under load | Bounded queues; 2 terrain jobs and 4 ground jobs per client; a new teleport cancels the older build; frames wait instead of piling up | Dev's queues and classes | **Native** for safety. Dev's priority classes and warm-ahead are richer and still needed |
| Workers | Threads in one process | Separate processes | **Mixed.** Threads need no copies and one cache. Processes survive a crash, a hang or a leak and can be replaced to give memory back. Decide this openly; at least contain panics and detect hangs first |
| Python in between | Not possible | Front (messages) and job seam (work) | **Plan.** Without a seam no player can use native code until nearly everything is ported |
| Map source | Overture PMTiles only, map tags alone | Same bytes as DuckDB on Parquet, plus OSM, lidar | **Plan** for equal output; its own comments say joined tags, split lanes and measurements are left out (WH/road_tiles.rs:3-7). PMTiles is a good quick source for the provisional block; dev uses it by default for the layers it holds whole (mapdata.py:95-100) |
| Terrain materials | Only the materials used, compact numbering, files named by global id (WH/world/materials.rs:9) | Dense array of all slots | Native is smaller on disk. Its README says dev's repaint code cannot use such files, so do not mix the two in one session |
| Caches | Decoded tiles within a job, one 14 MiB sliding window with at most 16 inputs and 3 MiB packed data (WH/elevation/mirror/terrain.rs:28-30), snow shards 48 or 128 MiB | Block cache, revisit packs, plans, facts, keys | **Plan.** Native keeps nothing after a session, so every visit is built again. In exchange it cannot leave a wrong item in a player's cache |
| Memory limits | A fixed budget split over workers at start; refuses to start below 4 MiB each (CW.rs:361) | Tiers, watchdog, process replacement | Native accounting per buffer is better; **dev's reaction at run time is needed as well** |
| Stuck client | Stops sending to it, never drops it (TR/wire.rs:21-31) | Cut off above 32 MiB waiting (D:206) | Native for memory; it still needs a time limit so that a dead client's leases end |
| Bad JSON | serde refuses `NaN`, `Infinity` and lone surrogates and the connection ends (WH/lib.rs:268-322) | Python's reader accepts them | **Dev**, unless the mod is shown never to send them |
| Weather | One worker, shared forecast cells, 15 min slots, limits shared between processes | Port in H3 | **Native**, after the HTTP client is fixed |
| Snow | Same kernels as dev by `#[path]`, private and shared state separated | H3b | **Native**; repainting is the missing half |
| Radio, multiplayer | Nothing | H3 / H3b | Plan |
| Shared source | 20 `#[path]` includes from `native/earthfast/src` | Same rule in the plan | Equal. It means dev's kernel changes arrive by merging |
| Proof against dev | Fixed expected bytes and digests in tests | Recorded runs compared in CI, drift guard | **Plan** |

**Recommended change to the plan:** drop the new `native/world/host`. Use `transport` + `world-server` + `world-host` as F2/H3 base, make the
launcher backend a crate of its own, and add there (1) the relay for messages it does not know, (2) an adapter for Python workers. That joins
both routes: native owns the socket early, Python keeps answering the rest.

## 6. Quality

| Crate | Files / lines | Tests | `unsafe` outside tests | `unwrap` / `expect` / `panic`-like outside tests |
|---|---|---:|---:|---|
| world-server | 85 / 22,180 | 259 | 4 (process times, WS/host/pool.rs:24-56) | 30 / 1 / 3 |
| world-host | 61 / 15,582 + 1,778 in tests/ | 141 + 37 | **0** | 43 / 22 / 3 |
| transport | 5 / 1,610 | 19 | 1 (TR/lib.rs:184) | 0 / 0 / 0 |
| elevation | 1 / 185 | 3 | 0 | 0 / 0 / 0 |
| launcher cached_world | 13 / 4,139 | 35, plus 35 in launcher/tests | 19, all system calls | 22 / 3 / 0 |

Test counts are `#[test]` lines, 4 of them ignored. Another agent's log (`nhlogs/ws-test.log`, not my run) shows 273 passed, 0 failed
for world-server; the difference is probably tests inside the kernels it includes from earthfast (not checked). I ran no other suite.

- **Not in CI.** `.github/workflows/quality.yml` and `tools/quality_gate.py` of `nh` name none of world-server, world-host, transport, elevation or
  launcher. earthfast is not a workspace and does not depend on them, so its tests do not run theirs. Windows behaviour is therefore unproven here.
- **Limits:** frames 16 MiB, elevation body 2 MiB (WH/elevation/mirror/local.rs:12), WorldCover file 512 KiB, 512 cells, 8 MiB a job,
  forecast 256 KiB, 256 terrain files outstanding (CW/files.rs:18), 1-64 workers. Inputs from disk and socket are checked before use.
- **Determinism: good.** `libm` pinned to 0.2.16; my search found **no** platform sine, power, logarithm or fused multiply-add
  outside tests in any of these crates. No thread-pool library. Parallel projection hands rows over in order and has a test for 1, 2 and 3 lanes
  (WS/terrain/resident/bands.rs:185). Hash maps I looked at serve lookups; output order comes from vectors or sorted maps. I did not trace every one.
- **Style:** small files, clear ownership notes, tests against dev digests. Weak side: a lot is finished far ahead of any caller.

### Defects and risks (by reading, not reproduced)

1. **A panic in a terrain build loses the player's join.** WH/world/first_pool.rs:86-109 has no `catch_unwind`: the worker thread ends, no answer is
   sent, its credit is never returned (`pending`, :37), and the pool is one worker smaller. The ground and snow pack workers do catch (WH/workers.rs:119).
   Slow or hung builds are not noticed either.
2. **39 + 28 message kinds are dropped without reply or log** (CW/backend.rs:188). The mod waits for its own timeouts.
3. **A crashed game keeps its terrain files for the server's life.** The launcher calls `begin_sweep(swept, None)` (CW.rs:563), and pinned leases are only
   freed with that missing game check (maintenance.rs:134, leases.rs:311). They count against the 256 file limit; after enough crashes builds are refused.
4. **RAM is never read** (CW.rs:258), see 3.2.
5. A point outside the first block, with the car placed there, ends the join with an error (`NeedsGroundLookup`, WH/world/provisional.rs:17, 159).
6. The HTTP client ignores a system proxy and company certificates.

### Drift against dev c329067d

Dev has 1,149 commits after the merge base (2026-12-22 to 27). The protocol table, `dem.py`, `mtarchive.py`, `weather.py`, `snow.py`, `gravity.py`, `l0roads.py`, `climate.py`,
`overture.py`, `geodesy.py` and `budget.py` are unchanged. Wire versions still agree (geoTiles 17, trafficVisuals 2, WH/streams.rs:12-15).

- **Stale:** dev now draws New Zealand's scrub (WorldCover class 20) as bush, `surface.py:150-180`. Native still maps 20 to dusty ground everywhere,
  WS/terrain/cover.rs:197, and keeps bush on steep land for class 10 only (:195, :225). Output differs there.
- **Arrives by merge, fixed test values may change:** ice sublimation in `native/earthfast/src/snow.rs` (its self-test constant in `snowpack.rs` changed), which
  world-host includes by path (WH/lib.rs:45, 54).
- **Not affected in the covered parts, by reading:** `roads.py` (+173/-20), `blockworker.py` (+79/-27), `earthd.py` (+38/-8).

## 7. What to do first

1. Put the five crates into the quality gate on Linux and Windows. Without this nothing else counts.
2. Fix defects 1-4, and log and answer unknown requests.
3. Bring in dev's New Zealand rule and run the merged tree against dev's bytes.
4. Move the launcher's backend into a crate and give it the relay and the Python worker adapter. Then H4 can start with everything else still Python.
5. Next native content: elevation download, sea and polar sources (rest of W1), then plans and grading. Then the far field.

## 8. Limits of this report

- Read in full: transport, elevation, world-host without its inline tests, and of world-server the host, terrain, gravity, memory, CPU and startup files.
  Of `WS/terrain/roads/*` and `WS/server_flags/*` I read headers and public functions only. Launcher: `cached_world*` nearly in full (end of manual.rs
  and embedded.rs tests not), the rest by search.
- "Absent" means: no handler or sender found by reading the dispatcher and by text search in world-server, world-host, transport, ground-query and launcher.
- Other drafts (#2122-#2171, #2207-#2219) were not compared; they may hold pure code for absent rows.
- "Complete" means the logic is there by reading. Equal bytes were not checked by me.
