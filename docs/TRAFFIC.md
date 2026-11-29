# Traffic

The local and distant traffic, the junctions and the AI routes they follow.

## Distant traffic lights (#565)

Moving headlights and taillights make distant roads and bridges look occupied without spawning vehicles. The setting
**Distant traffic lights** is in BeamNG.Earth's graphics settings. It needs Roads and nighttime. By default it
also needs BeamNG's traffic state `on`; removing traffic stops the effect. The opt-in **Distant lights without
traffic** switch keeps the effect running when game traffic is off, using the same object/work limits. The main
switch still controls both modes. The population follows road length, class and local hour;
it is an impression of traffic, not live traffic data. A quiet road does not receive a city's allocation.
**Distant traffic quality** selects Low, Medium or High. Lower levels reduce the surrounding population and
resource use without changing drawing distances or reallocating cars when turning or zooming. High preserves
the dense population; the overall Low/Medium graphics presets also choose the matching traffic quality.

This is the implementation guide. The wire contract is in [server/README.md](../server/README.md), and the
[verification note](research/2026-11-01-distant-traffic-pr.md) records the tested scope and remaining checks.

## Code map

| Part | Responsibility |
|---|---|
| `native/earthfast/src/traffic.rs` | Filter, deduplicate, split and rank road/deck pieces; reserve class quotas; build lane geometry; retain bends and relief; enforce producer limits. |
| `server/distanttraffic.py` | Marshal shared road rules, projections, lane shifts and elevation samples to `TrafficRoutes`; write atomic tile JSON. Uses the bundled native module (139 on this dev base); no Python algorithm fallback. |
| `server/blockworker.py:traffic_geo` | Run the builder in the existing far-building worker pool; share the far bridge slabs' profile store and normal map/height sources. |
| `server/earthd.py` | Negotiate the optional capability and own two existing geotile `Tracker`s per connection. |
| `mod/.../beamngEarth/distanttraffic.lua` | Pure route validation, interpolation, ownership, density and view math; bounded incremental preparation. |
| `mod/.../beamngEarth/trafficvisuals.lua` | Own the world population, emissive-plane pool, motion, fades, file retries and cleanup. |
| `mod/.../beamngEarth/core.lua` | Dispatch messages, supply anchor/physical box and schedule work through the governor; reset/restore at level boundaries. |
| `settings.lua`, `earthSettingsStore.js` | Persist and expose the switches and quality through the existing settings flow. |
| `levels/beamng_earth/art/shapes/beamngEarth/traffic/` | Original plane, radial DDS texture and shared emissive material. |

`mod/.../beamngEarth/` above means `mod/beamng_earth/lua/ge/extensions/beamngEarth/`.
The effect creates no AI nodes, collision, shadows or real light sources and never deletes a physics vehicle.

## Producer and coordinates

The near Z14 tracker covers 5.5 km, including minor/unpaved roads. A major-road tracker covers 11 km with a
4.5 km inner skip. Both use the existing worker pool with one job per tracker in flight. Missing map cells are
prefetched; the job returns without waiting for a download. Disabling the feature stops new requests.
These two trackers disable the shared tracker's rebuild-history diagnostics: visited keys are not retained after
their tiles drop. Existing terrain/building/vegetation tracker defaults are unchanged.

The builder reuses `roads.road_specs`, `ground_parts`, `lane_shifts`, driving widths, handedness and speed rules.
Rust splits long parts into stable 2 km chunks. Ids are `feature:gPARTcCHUNK:DIRECTION` for ground and
`feature:bPARTcCHUNK:DIRECTION` for bridges, independent of the
receiving tile. Both streams can own the same route. Each direction follows its lane, sampled at up to 20 m
intervals, with the tile frame's curvature included in Z. Separate XY and height-profile simplification keeps
both bends and relief. The serialized sideways offset is zero: the points are already in their lanes.

`TrafficRoutes.next()` admits a piece before Python samples its heights. Python supplies shared lane shifts to
`lane_points()`, samples the returned lanes and calls `accept()`. Rust performs selection and compaction;
Python neither reimplements those algorithms nor samples every rejected ground candidate in a dense city.

Bridge heights come from the same anchor-free `BridgeProfiles` store as the far bridge slabs. `ChainView.parts_with_ids()`
retains the profile owner's `(fid, part index)` rather than deriving identity from the requested tile or matching
geometry. Deck samples are already world Z, including curvature; `deck_heights()` supplies them without terrain sampling
or adding curvature twice. Missing/non-finite deck profiles produce no route; there is no fallback to water height.
Solving a previously unseen bridge uses the existing road-worker profile cache, outside the render loop.

Tunnels remain excluded. No imaginary connections are made across junctions or missing parts; route ends fade.
Current speed is constant along a route and this
cosmetic stream does not simulate junction priority, signals, queues or actual vehicle movements.

## Bounds and recovery

| Resource | Limit |
|---|---|
| Near tile | 128 paths, 8192 points; 512 points per path |
| Major-only far tile | 32 paths, same point limits |
| Client route cache | 384 tiles, 8192 prepared routes, 196608 prepared + pending points |
| Deferred tile files | 384 descriptors; no retained copy of their rejected geometry |
| World pool, including retiring assignments | Low: 512 cars / 1024 planes; Medium: 1024 / 2048; High: 2048 / 4096 |

Producer quotas reserve space for major, local and unpaved roads before unused capacity is filled. Stable hashed
priorities avoid dependence on map-cell arrival order. Spacing ranges from 50–100 m per direction on major roads
to 220 m residential, 500 m service and at least 1600 m unpaved / 3000 m track. Fractional quiet-road demand uses
stable slots. Local-hour density thins those slots and the global ceiling. Demand around the player shares the
population between below 2.5 km, 2.5–6 km and beyond 6 km, reserving at least 20% for distant demand when present.
The local-hour curve interpolates smoothly between these fractions of peak traffic: 00:00 8%, 02:00 3.5%,
04:00 1.5%, 06:00 14%, 08:00 70%, 12:00 65%, 17:00 100%, 18:00 97.65625%, 21:00 50%, 22:00 45%,
back to 8% at midnight. The 18:00 knot preserves the accepted rush-hour density while the later evening eases.
The overnight minimum leaves isolated vehicles rather than a continuous highway stream; it is an artistic
density curve, not measured traffic. Quality scales the same curve without changing the time of its peaks.
The quality cap applies to that whole population, including roads behind the camera. Narrowing the field of view
therefore shows fewer of the same cars instead of filling the smaller view with replacements.

Headways form a stable renewal sequence rather than one car per equal spacing cell. Twenty percent of the
route length reserves a minimum gap; the rest follows bounded exponential weights, normalized to the remaining
length. Gaps stay ordered, including at wrap, because all slots share the route speed. At most 128 phase offsets
are cached per prepared route and released with it; frames only sample existing offsets. The stable rank mixer
decorrelates adjacent slot numbers before phase, density and pool thresholds; linear ranks produced repeating
three-car groups on long bridges. Road-local slot density, constant route speed and phase bounds are unchanged;
individual fractional counts and selected identities can differ between versions. Looking away or toggling
does not reshuffle the same route's slots.

Tile admission is atomic at the point/tile limit. A rejected tile is not marked received by the route store.
The renderer retains its current-session file descriptor and retries after capacity is released, at most one
bounded tile read per 50 ms under the governor. Duplicate/dropped descriptors do not retain geometry. Descriptor
overflow or a missing retry file requests both current streams again through the existing `reset: true` field,
with a ten-second cooldown and only when space is available. Dropping either stream releases only its ownership;
the final owner releases the route. Prepared-route saturation keeps bounded queued work until routes drop.
Admission compacts stale/completed queue records at the tile limit, even while a saturated head cannot advance;
tile/drop churn cannot grow the preparation queue beyond 384 records.

Capacity can delay coverage; the ceiling is deliberate. High-latitude tile counts and multiple distant foci still
need broader field testing. Do not remove bounds to hide a coverage issue.

## Rendering and lifecycle

The camera's distance fade starts at 350 m with a 300 m ramp. The physical terrain box adds a 100 m exclusion and
400 m ramp to avoid overlap with ordinary traffic. Major roads fade out by 10 km and local roads by 6 km; ends
fade over 30 m. Facing blends white/red planes. New source data and re-enabling fade over two seconds.

Population admission uses the player's position (the physical box centre if unavailable), road data, density
and the physical box, independently of camera position, orientation, FOV or aspect. Slots are ranked at their fixed
phase rather than their moving position: crossing a distance band or wrapping a route must not replace traffic
on another road. Density is checked every two seconds; a change of at least 1/2048, source/box changes, quality
changes or player movement over 50 m trigger a cooperative rescan. Existing assignments keep
moving during scans. Established actors remain allocated behind the camera, so revealing them needs no admission
or view cache. Genuine new assignments, source data and enabling fade over two seconds; a mature route cannot
make a newly admitted slot flash at full brightness. Distance fades and facing still use the actual camera.

Preparation and scanning share a cooperative 300 microsecond slice, with up to 150 microseconds / 16 steps for
preparation. The existing governor charges this work. Native creation is limited to two car pairs per frame;
up to 64 pooled pairs can be reassigned. Placement, sampling and color uploads run at 45/24/12 Hz by distance.
Outside the padded view, existing actors cache their pose at 2 Hz and keep their native planes hidden without
uploading hidden transforms or colors. A conservative swept-motion guard and endpoint-wrap check refresh a
stale pose when it could enter the view, including when preparation is blocked. The camera affects this LOD and
the visibility counter, not population admission. High's world pool is larger than the former 512-car view budget;
it costs more objects and memory. Quality reductions trim free pairs incrementally after their actors fade out,
at most eight pairs per frame. It still needs full CPU/GPU checks on weaker hardware.
An origin change forces every distance band to move in its first frame. Unchanged paused objects avoid uploads.
Engine calls and JSON reads can exceed a cooperative slice; these are work limits, not a hard frame deadline.

Traffic/night/roads/setting gates are checked twice per second. The independent switch bypasses only the traffic
gate; it neither spawns vehicles nor enables physics traffic. Its value persists across restarts and defaults to
false for existing settings files. Disabling fades actors out, retains route data,
and deletes idle plane pairs incrementally after 30 seconds. Teleport clears objects and the population plan. Session/mission
reset deletes all owned objects and route/deferred data. A level start restores capability from the saved hello
if the connection survived; the first request after cache reset asks the server to resend both streams.

## Run and verify

Use the normal developer setup in [README.md](../README.md#developer-setup): rebuild the native module after a
Rust change, sync the mod and start the matching source companion with `python start.py`. A downloaded release
does not include an unmerged branch. Close the other companion first: both default to port 47613. Start the game
and load BeamNG.Earth, enable traffic and select a nighttime view. No probe extension is needed for normal use.

Read-only in-game Lua diagnostics:

```lua
beamngEarth_core.serverHello().trafficVisuals       -- 2 when negotiated
beamngEarth_core._trafficvisuals.status()          -- world/visible counts, pending/deferred work and Lua timing
```

From a Python environment with the server requirements and the native module:

```text
python -m unittest discover -s server/tests -p test_distanttraffic.py
python -m unittest discover -s server/tests -p test_protocol_agreement.py
luajit mod/tests/test_distanttraffic.lua
luajit mod/tests/test_trafficvisuals.lua
luajit mod/tests/test_core_stubbed.lua
luajit mod/tests/test_settings.lua
```

The pure tests cover route ids, sides/speeds, relief, quotas, finite samples, ownership, saturation recovery and
protocol gates. Engine fixtures cover quality changes and pool limits, population stability through
zoom/turn/aspect/camera movement, immediate reveal from a cached off-screen pose, admission fades, pause,
rebase, traffic removal
and cleanup. `probes/traffic_metrics.lua` samples module/frame costs without changing the scene;
`probes/traffic_glow_assets.py --production` regenerates the original glow assets into a supplied output directory.

In-game acceptance: compare the same camera/time with on/off; turn away and back after 3–5 seconds; remove and
respawn physical traffic; toggle roads and the setting; pause/resume; drive across the physical-box boundary;
then check a genuine driving rebase, teleport and reconnect. Record screenshots, counts and errors. Eligibility
counts do not establish occlusion-visible pixels; Lua timings do not measure full CPU/GPU cost. The current
[integration note](research/2026-11-01-distant-traffic-pr.md) records the tested boundary and remaining checks.

## Roundabouts, narrow streets and curved AI routes

The streamed road graph now retains tighter curves on narrow streets, keeps recognised roundabout rings
one-way, and gives incoming traffic lower priority than circulating traffic. The changes use geometry,
road attributes and the existing driving-side setting, without location-specific rules.

## Behaviour

- Recognised rings inherit their mapped circulation. Where a direction is missing, it follows the other
  mapped arcs, or the driving side if the whole ring is unmapped. Mainland-style traffic circulates
  counter-clockwise; left-hand traffic circulates clockwise. Explicit mapped directions take precedence.
- Incoming external arms have give-way signs, including at rural roundabouts. The stock AI's edge
  drivability comparison gives the ring priority. No stop-sign controller or traffic light is installed
  on the ring, and no unsupported yield signal action is used.
- Roundabout rings and their immediate entry edges have a maximum driving target of 30 km/h, reduced
  further by tighter curvature or a lower mapped limit.
- Curve simplification uses a width-dependent tolerance of 0.1 to 0.6 m, and shorter graph edges on narrow
  roads. Finite-chord distances retain hairpin reversals that the old infinite-line calculation erased.
- Driving targets account for curvature using 2 m/s2 lateral acceleration and spread reductions along
  each road with 2.5 m/s2 braking. Two-way carriageways under 5.5 m have a 30 km/h target cap. These are
  driving targets, not new legal limits: mapped limits and the road-sign values remain authoritative.
- Speed-limit changes within a source segment now have separate graph edges. Long roads crossing the
  graph window remain present even when both original endpoints are outside it.
- Reliable building-to-building measurements can produce local carriageways as narrow as 3 m, with
  narrower sidewalks where necessary. The carriageway and sidewalks fit within the measured width.
  Existing measurement-confidence checks and upper width bounds remain in place.

## Validation on Windows, 2026-10-19

142 Python tests passed across the traffic graph, roundabout detection, street furniture, widths,
road generation, grading, junctions, sidewalks, parking, road meshes and surfaces. The new scenarios
cover mixed geometry directions, mainland and left-hand circulation, mapped direction precedence,
ring priority, rural give-way signs, through-road rejection, narrow building gaps, S-bends, hairpins,
braking profiles, unchanged straight motorway limits and speed-limit transitions.

The builder was also exercised offline on 12 cached source cells around Les Sables-d'Olonne, France,
using cached land cover and building measurements. That sample produced 6,269 nodes and 6,537 edges,
compared with 4,601 nodes and 4,871 edges using the previous graph builder on the same source inputs.
The extra curve detail has a node/memory cost; this is not a claim of improved frame rate.

A temporary candidate graph was loaded into the running BeamNG.Earth level through the game's MCP
server. New nodes used heights interpolated from the active server's original graded/deck graph,
so the existing world's physics and rendering were retained. The engine accepted a clipped graph
of 1,179 nodes and 1,218 edges. Three stock traffic vehicles were observed over ten samples for about
30 seconds; recorded movement was approximately 165, 251 and 156 m. The changed Lua module compiled
in the game and its give-way sign resolved to an existing stock asset. The original graph and the
initial traffic-off state were restored, keeping the original player vehicle.

This is a runtime smoke test of the generated graph, not an end-to-end validation of a rebuilt world,
every roundabout, collision-free driving or long-session performance. Ring recognition remains a
geometric heuristic, and close encounters on shared narrow lanes still use BeamNG's stock AI.
Longer multi-vehicle roundabout, UK, steep-street and dense-city tests remain necessary.

Additional protocol checks found two existing failures in `AgreementTableTest`: the protocol test table
does not include the existing `open_page` message and its `url` field. Both failures reproduce using
the unmodified upstream `core.lua` and `earthd.py`; neither file is changed by this contribution.
The protocol suite finished with 29 passes, these 2 failures and 1 skip because standalone LuaJIT
was not installed. The source environment's `pip check` and `server/earthd.py --help` also passed.

## Run the source version

Use the normal source-install workflow in [QUICKSTART.md](QUICKSTART.md). Stop any running companion
server before starting another one on the same port. Run `install.py` with a compatible Python,
then `run_server.bat` on Windows or `run_server.sh` on Linux. Reload the BeamNG.Earth level after
updating the mod so new street-furniture groups are loaded. A packaged executable from an earlier
release keeps its bundled server and does not automatically use this checkout's changes.

For the targeted Python checks, run from the repository root:

```text
python -m unittest discover -s server/tests -p test_european_traffic.py -v
```

The stock engine behaviour used for priority is documented in
[the existing navgraph research](research/2026-10-10-navgraph-traffic-signals.md), section 4.4,
and was checked against the installed game's `lua/vehicle/ai.lua` during this change.

## Adaptive traffic and junction priority

From ProxyFirewall202's PR #728 ("Adaptive Traffic Density and AI Safety Improvements") and the three commits on
PR #773's head that did not come in with its merge (22ba0aee, c15f1ecf, 5e9988bf), ported onto dev on 2026-11-10.
Both parts are off by default: neither has been checked in game yet.

## Population target (setting "Adaptive traffic amount", off by default)

`server/traffic.py` combines a smooth nearest-settlement curve with drivable-road length sampled inside a 750 m radius.
The settlement catalogue is the bundled Natural Earth populated-place layer in `maplayers.js` (`server/settlements.py`,
no network); its scalerank is only a coarse settlement-size proxy. Road density, built-up share and road class
contribute to the target, while motorway mainlines and confirmed divided carriageways (a matched median) double it.
Tracks and busways do not count as traffic roads. When the settlement catalogue or player coordinates are unavailable,
the model falls back to the mapped road network.

`navgraph.build` attaches the profile to every graph as `trafficProfile` (one vectorised numpy pass over the roads near
the graph's centre, a few ms per graph, built every 400 m in the navgraph worker thread). The edges are unchanged.

A road OpenStreetMap tags `smoothness=bad` or worse (`very_bad`, `horrible`, `very_horrible`, `impassable`) carries a
rough-road flag on its graph edges (`navgraph.ROUGH_SMOOTHNESS`, the edge's 11th field); its speed target is unchanged.
The speeding traffic (`speeding.lua`) keeps to the limit there instead of its habit over it (`navgraph.speedProfileAt`).

In the game (`navgraph.lua`, `M.ADAPTIVE`, Settings > World > Adaptive traffic amount) the stock traffic's active
amount (`gameplay_traffic.setActiveAmount`) moves toward the profile's target by one car at most every 5 s, never above
the player's own amount (the ceiling found before it was touched, or the cars spawned). After a teleport the new
place's amount is set at once instead of the old one. It waits while the pool is held for a teleport and while an
occupied traffic car is protected; an amount changed by someone else (the radial menu, the game's UI) becomes the
player's amount, a ceiling of 0 (traffic toggled off) is left alone, and switching the setting off puts the player's
amount back. The check runs once a second. `beamngEarth_core.status().trafficAdaptive` shows the state.

## Junction priority (BNE_PRIORITY_STOPS=on, off by default)

At unsignalised junctions the roads are ranked trunk > primary > secondary > tertiary > unclassified > residential >
living street. The road through the junction is its two highest-ranked arms (so a road whose class changes there does
not stop); every lower arm coming in gets a stop sign, a stop line and an AI stop, in the country too, and the AI
graph's approach edges carry the same order in their drivability (the stock AI gives way on the lower one; the road
through comes in 2 m/s slower). Mapped signals take precedence; with no infrastructure data the hierarchy wins over
guessed signals. Sweden keeps its own rules, Germany's junction kernel its junctions. Junctions with a link or a
motorway (ramps and merges), and arms of service roads, driveways and tracks, are left as before.

One fix from the PR is on for everyone: no stop sign stands on a one-way arm that only leaves a junction.

## Left out, and why

- **Per-driver speed deck** (15 slightly over the limit, 4 near it, 1 faster): dev's `speeding.lua` (2026-11-09) gives
  every traffic car a habit from its country's profile through the same `ai.setSpeed`; two systems would fight.
- **Spawn-speed impulse after respawns**: in dev since PR #773's merge (`navgraph.lua` launch, with a 0.4 s delay
  instead of 0.12 s after a respawn once read 63,000 mph).
- **Freeway lane preference at spawn** (`ai.laneChange` once by speed profile): the AI's later plan nodes come back in
  its own lane (as `overtake.lua` found), so a one-time shift does not hold; dev's `overtake.lua` passes slower cars.
- **650 m route halo for large blocks and the 1800 m server window**: the same as `HALO_M` / `FAST_HALO_M`, which are
  off for their measured frame cost (87.9 / 84.5 fps against 92.8 / 88.2 without, 2026-11-06); the signal clipping to
  the physical block only matters with a halo.
- **Appended edge metadata** (legal speed, class, divided, built-up): only the speed deck and the lane preference read
  it; it would add ~25 bytes to every edge of every graph the game decodes.

## Validation

`server/tests`: test_traffic, test_settlements, test_navgraph (the profile, priority stops in the graph),
test_european_traffic (PriorityStops), test_furniture. `mod/tests/test_navgraph.lua`: the amount's steps against a
stubbed `gameplay_traffic` (cap, toggled off, changed by the player, back off). Not yet in game: the stock pool's
response to `setActiveAmount` while driving, and how the priority stops look and drive.
