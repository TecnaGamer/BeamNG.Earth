# Diagnostics

Where the time goes and how to read it: the profiler, the network and storage counters, the streaming contract, and the crash investigation.

## Live performance profiler

This PR includes upstream dev `b41b4b04edffab6083e78b0c2ef41982869287b2`
(2 November 2026) and a resizable, tabbed native ImGui interface.
The profiler remains optional and off by default. World-generation features are
reviewed separately; the generic pool hooks also cover upstream's photo process.

The current audit retains the responsive resource-tab UI from `ddfc3e0c` and
checks both the independent profiler and the combined world-generation build.
Upstream's process-pool timeout starts at executor admission rather than confirmed
worker execution. Its timing regression fails on unchanged upstream in this
Windows environment and is reported separately from profiler regressions.

Open **Pause menu → BeamNG.Earth → Interface → Detailed performance profiler**.
The option starts off each session, including when an older settings file says it
was enabled. Enabling it starts continuous collection and opens a
resizable window while the Earth level is loaded. Drag its edges or corner to
resize. The minimum size is 560 x 480 logical pixels, adjusted for the game font
scale. Wide windows put a selected-frame inspector beside the charts; narrower
windows move it into **Selected frame / Details** below the charts. Drag the vertical
and horizontal dividers to redistribute space. The window remembers its size and
position; tab, history range and divider positions are saved separately in
`/settings/beamngEarth-profiler-layout.json`. Short windows scroll the content
while retaining tabs, capture controls and metric-scope notes.
Closing it or choosing **More... > Status overlay** leaves a small status window while
collection continues. **Open profiler** returns to the full view without resetting
history. **Stop profiling** or turning the setting off stops collection. The
mode resets to Essential at settings load, and starting another session requires a fresh opt-in.
Use matching mod and server sources. Older servers still allow game-frame timings;
the window explains when worker telemetry is unavailable.

Collection has no time limit. Frame history rolls over at its capacity instead of
ending the capture. Live frame feedback refreshes every 250 ms in Essential and
100 ms in Full; the server feed retains its one-second / half-second cadence.
The window shows the elapsed capture time and total frames sampled separately
from the bounded recent history. Collapsing the window keeps collection running.
**Freeze display** holds the displayed frames, worker and I/O data while all
collection continues; **Resume display** immediately catches up to recent data.
**Export** exports the displayed data, including the held snapshot when
frozen. Changing collection mode, level or server session starts a fresh history.

Choose **Essential** (the default) or **Full** beside the toggle or inside the
window. Switching modes starts a fresh capture. Essential keeps frame/FPS history,
CPU/GPU totals, traffic counters, average service latency, failures and disk space.
It skips detailed engine CPU/GPU API queries, Earth scopes, worker/stage tracing,
latency distributions, cache-read timers and OS process I/O sampling. Its frame
history is capped at 180 frames, versus 600 in Full; server updates arrive once
per second instead of twice. These checks are disabled during collection, not
merely hidden. No performance improvement is claimed without a native benchmark.

The tabs are **All**, **GPU**, **CPU**, **Network**, **Disk**, and **Server**, in that order.
All is the initial default; the last selected tab is remembered thereafter.

- **All:** separate CPU, GPU, network and cache history lanes, a shared time
  cursor, capture metrics, measured-work table and live worker queue counts.
- **GPU:** reported GPU total, asynchronous render-pass history and ranked pass
  costs for the selected observation.
- **CPU:** CPU work, wall-frame interval, GPU wait, engine phases and Earth Lua
  scopes. **World generation / server workers** preserves the existing worker
  timeline, active/queued jobs, pool statistics and nested stage details.
- **Network:** received payload and estimated sent bytes, local application RTT,
  filterable service rows with response averages/p95, failures and details.
- **Disk:** instrumented cache reads, produced-file output, read latency,
  misses/errors, cache quota, volume capacity and optional process-I/O details.
- **Server:** connection and application round trip, snapshot telemetry age,
  measured jobs and recent failures, with worker timelines in Full mode.

Click a chart or **Inspect worst** to freeze the displayed capture and inspect a
frame. The selected frame persists across tabs. **Follow live** clears selection
and catches up to the ongoing capture. History cycles through 5, 10 and 30 seconds;
the frame ring remains bounded at 180/600 samples, so a selected time window can
contain less frame coverage at high frame rates. Empty time is not stretched or
filled with invented samples. **Target** switches between 60 and 120 FPS budgets.
CPU/GPU lanes share a millisecond scale; network/cache lanes use separate MiB/s
scales. The white CPU-lane trace is wall-frame interval, not CPU work.

Full adds:

- Frame wall time, FPS, p95/p99, worst frame and history of the last 600 frames.
- Stacked columns for every captured frame: engine CPU phases, GPU passes and
  Earth Lua scopes in separate lanes. Hover to read costs, click to select a frame,
  or jump straight to the worst displayed frame. The scale fits captured spikes
  and shows 60/120 FPS budget guides.
- Focused observations showing expensive phases, peaks, slow-frame occurrences,
  intentional pacing, missing timing data and possible GPU pressure. Workload
  observations distinguish a long worker queue from long execution.
- Mean and maximum time for the mod's measured game stages.
- A ten-second timeline for each observed process/thread, with execution in blue
  and queue wait in the narrow amber track underneath.
- Running jobs, their sampled current stage, and queued jobs.
- Count, average, p95, queue wait and thread CPU time per pool over the last five
  seconds (at most 120 completed jobs), plus incomplete records and failures.
- Generation steps and an expandable breakdown of the most recent 20 jobs.
- **Freeze display** and **Export**. Export writes
  `/settings/beamngEarth-profiler.json` in the game's user directory.

## Network and storage

Network shows the local game/world-server application round trip, bytes
sent/received, socket errors and expired RTT probes. External service rows group
observed HTTP/HTTPS and helper TCP operations by scheme, hostname and port. Each
row shows average time to response headers, average complete-request/session
time, activity, bytes, transport failures, HTTP errors and rate limits. Filter by
active/problem/idle services and sort by latency, traffic or name. Full adds recent
latency graphs, p95 and jitter (standard deviation); stale worker reports cannot
leave a service permanently active. Summary graphs show network and cache rates.

Measurements are passive: enabling the profiler creates no extra external pings
or downloads. Services appear when used during the capture, including imagery,
elevation, metadata, updates and connected helper operations. Previously opened
idle connections are not enumerated. Response latency includes connection setup
and service processing; it is not an ICMP ping. Session duration also includes body
transfer and caller work within the download session. Application RTT includes
game/server scheduling; expired probes do not establish packet loss. Sent HTTP
bytes are an estimate of attempted application requests, not TCP/TLS traffic.
Redirect-hop timings and unrelated game/Steam/BeamMP connections are not measured.
Endpoint records never contain URL paths, query strings, credentials or headers.

Disk displays cache and generated-world volume capacity/free space, low-space
feedback, existing cache inventory/quota, instrumented cache-read bytes and output
notifications. Full adds cache-read operation latency and per-server/worker OS I/O
rates, sampled at most once per second. On Windows,
[GetProcessIoCounters](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getprocessiocounters)
covers all process I/O handles. Those rates are explicitly labeled; they do not
measure physical disk bandwidth or hardware latency. Cache output notifications
count reported produced-file sizes rather than physical writes. Capacity is
sampled every five seconds without recursively scanning the filesystem.

Each process retains at most 128 service records, evicting inactive records first,
and at most 64 recent latency samples per service in Full. The collector retains
at most 128 reporting processes; history graphs retain 120 rate observations.
Missing counters remain unavailable rather than appearing as zero.

The server sends monotonic `observedAt`, per-sample `at` and `intervalS` fields.
The client aligns that relative history with its packet-arrival timestamp. This
is approximate observation-time alignment, not clock synchronization or proof of
causation. An I/O rate describes a sampled interval, not an individual frame or
file operation. Older servers without timestamp fields can still show I/O
aggregates/details, but cannot populate the shared aligned chart. Service and
storage totals describe the displayed capture snapshot; they are not historical
per-frame records. The observed-work table labels averages and completed queries
separately and does not invent individual disk events.

Snapshot export retains raw bytes/s, milliseconds, frame observation timestamps,
selected frame/tab, time range and data-scope metadata. UI caches are omitted.

## Reading the timings

CPU phase times come from `Engine.Debug.getLastPerformanceMetrics()`. GPU pass
times come from `Engine.Debug.getGpuTimings()`, verified against the running
Direct3D12 game: it returns `{passName = milliseconds}`. CPU work, GPU total and
GPU wait counters use the game's `$fps::cpuTime`, `$fps::gpuTime` and
`$fps::waitForGPU` registry values. Memory counters are never treated as timings.
Unsupported values are missing, not zero. GPU pass panels disappear if the API or
renderer cannot supply them.

GPU queries are asynchronous. CPU and GPU charts share **observation order**;
the API does not provide the exact CPU-frame identity of the completed GPU query.
They are separate parallel lanes, never added together. Earth scopes are nested
within CPU Lua work and are shown separately as well. Unattributed time is labeled;
reported durations that exceed an interval are retained and flagged, not rescaled.
The graph hides only sub-pixel rectangles; raw durations remain available in the
selected-frame list, legend and export.

Wall execution time includes I/O, locks and time waiting for other workers. Queue
time ends when the function starts in its worker, so process startup and task
serialization are included. CPU time comes from `time.thread_time()` in the actual
executing thread; work delegated to other threads or processes has separate rows.
Parallel jobs and inclusive nested steps overlap. Their times must not be added
as though they were sequential pieces of one frame.

Stage scopes cover elevation sampling, imagery rendering and assembly, terrain
generation, grading, surface data and paint, building plans/site selection/mesh
assembly, road meshes, geometry assembly/serialization and native shape encoding.
Explicit server thread executors and respawning process pools are instrumented,
including thread executors inside process jobs. Remote helper computation is
represented by the local peer I/O job's wait; its remote CPU time is not measured.
Event-loop/default-executor work, maintenance threads and uninstrumented function
bodies are not individually timed. Game frame wall time includes engine, physics,
rendering and system work beyond the mod's stage timers.

Workload rows are driven by observed activity, with a five-second window; there
are no mandatory building-generator panels or imports. Missing optional systems
never create placeholder rows. Their older recorded timings remain in the bounded
raw export, while their inactive live rows disappear.

This is diagnostic instrumentation and has measurement overhead. No detailed jobs
or frames are collected before opting in. Turning it off stops new root-job
tracing; already traced jobs can finish emitting bounded metadata, which is
discarded after the capture session changes. The manager starts on first use and
remains idle until server shutdown. The diagnostic sampler sleeps without jobs.

## Transport and bounds

`hello.runtimeProfiler = 2` advertises modes, I/O and RTT support. The mod requests
`{type: 'runtime_profiler', enabled: true, mode: 'essential'|'full', probe: integer}`
every 1000 ms in Essential or 500 ms in Full while enabled in the Earth level.
The server immediately acknowledges probes with `runtime_profiler_pong` and
publishes `{type: 'runtime_profiler', profile: ...}` once per second in Essential
or twice per second in Full. A version-1 server supports Full worker telemetry
only; Essential leaves that tracing off. With multiple subscribers, the server
uses Full if any subscriber requests it. Essential clients receive reduced data,
and the window explains when another client keeps Full collection active.
Subscriptions expire after three seconds without renewal; collection stops when
no subscribers remain. Snapshot queue RPCs run outside the event loop, and updates
are skipped for clients with more than 256 KiB already buffered for writing.

Spawned jobs retain ordinary Future results, exceptions, cancellation and worker
admission rules. A bounded manager queue carries telemetry; full queues drop
metadata instead of waiting for queue space. History retains 512 in-flight records,
120 completed jobs and 64 named scopes per job. Current stages are sampled every
100 ms per interpreter. Missing end events, crashes and cancelled futures become
incomplete records rather than permanently busy workers. Orphaned nested records
with no telemetry for three seconds are marked unknown. Incomplete records are
excluded from execution-time statistics.

To instrument another semantic step, import `step` from `runtimeprofiler` and use
`@step('Descriptive stage name')`. Decorators preserve public function names so
spawned-process pickling continues to work. Prefer useful phase boundaries over
per-vertex timers.

## Validation

The tabbed interface passed 181 Python cases (175 passed, 6 optional skips) and
the Lua profiler regression suites. Coverage includes timestamp fields over the
actual client/server protocol, tab isolation, shared selection, frozen exports,
responsive panel geometry and six hours of bounded continuous capture. A temporary
isolated-module smoke test received live engine and server telemetry in BeamNG
without Lua errors; full visual and mouse-interaction acceptance remains pending.

Run `python -B tools/check_runtime_profiler.py` with the server dependencies and
the existing optional LuaJIT-backed `lupa` runtime available. This covers threads,
spawned processes, nested worker threads, queue waits, original results/errors,
cancellation, process crashes, limits, subscription expiry/backpressure, protocol
agreement, settings persistence and stubbed game-loop integration.

The isolated profiler check at dev `50e41cac` ran 180 Python cases (174 passed,
6 optional skips) and passed 814 Lua assertions. The later combined check at dev
`11cc5557` ran 1,804 Python cases across 136 selected modules (1,794 passed,
10 optional skips), with no failures or errors. Matching CLI startup and both
profiler modes passed in legacy and v2 configurations. These runs overlap and
should not be added together as unique coverage.

On Windows, two worker tests encounter temporary-file cleanup errors from open
revisit-cache sidecars, also reproduced on untouched upstream at `50e41cac`.
All five worker tests pass with a test-only cleanup adapter that closes those
handles before deleting temporary folders; production code is unchanged.

Native BeamNG acceptance is still required: verify window sizing/readability,
live generation activity during a drive and teleport, closing/reopening, export,
and profiling overhead with the setting on and off. Offline checks do not establish
renderer correctness or an FPS improvement. The existing Ctrl+Shift+Y report
capture remains available separately.

## Independent upstream build

The profiler branch targets original upstream `TecnaGamer/BeamNG.Earth` dev
`11cc5557` (fetched 2 November 2026). It contains neither `server/buildgen` nor
`server/sitegen`. Its patch adds profiler files, timing decorators, thread/process
and I/O instrumentation, opt-in settings and tests. The world-generation branch
builds on it separately. The performance branch is independent of both.

## Server overview and startup

Server appears after Disk and shows the application connection, snapshot telemetry age, measured running/queued jobs and recent failures, plus worker timelines and statistics in Full mode. These timings are separate from game frames. Missing telemetry is explicitly unavailable.

Every settings load starts profiling Off with Essential (minimal) collection selected, even if a previous session saved Full or enabled profiling. The window opens only after explicitly enabling profiling.

## BeamNG menu styling and responsive layout (3 November 2026)

The floating profiler now follows the 0.39 menu references: charcoal surfaces,
orange active-tab underlines, inset arrow selectors, orange Export, muted blue
secondary actions and a matching status overlay. All six resource tabs remain.
The native window keeps its drag, resize, collapse and close behavior; it does
not become a full-screen menu. Theme overrides are scoped to this window.

At narrow widths, **More...** contains collection mode, history duration, frame
target and Export. The main toolbar always exposes Freeze/Resume display.
The expanded toolbar shows these controls directly. Mode changes still start a
fresh capture; freezing still holds only the display, not collection.

Metric cards wrap into rows and retain the game's font size. Frame/CPU/GPU
averages describe the visible history; I/O values describe the latest displayed
server interval. Sparklines use measured timestamps and leave missing intervals
blank. CPU, GPU, network and cache charts share the time cursor and a single
relative-time axis. Sub-pixel CPU/GPU observations are coalesced by the largest
cost in each lane/pixel, retaining spikes instead of averaging them away. Raw
frame history and exported measurements are unchanged.

At 960 logical content pixels, the inspector sits beside the charts. Below that,
selected-frame details and observed work become collapsed disclosures. The
four history lanes remain; short windows scroll rather than reduce text size.
Breakpoints, divider widths and saved chart height follow the game's font scale.

Wide layouts include an overview of the last 30 seconds (with blank space where
bounded capture has no data). Drag its handles to select a 0.25–30 second range,
or drag inside it to pan. This freezes the displayed snapshot. **Follow live**
clears the held time/frame and returns to current data. Selection and zoom range
follow resource tabs and are recorded in Export. The range duration persists;
an old capture's absolute time selection does not persist between sessions.

**Filter activity** matches literal, case-insensitive text across the observed
work table. Its rows retain their measurement scope: selected Earth scopes,
delayed GPU queries, service averages and measured cache-read averages. No
synthetic activity, bandwidth or event timings are introduced. Hover the footer
for timing/interval interpretation and bounded-history notes.

Refresh validation: 957 Lua assertions passed across ten suites, including
capture lifecycle, frozen export, tab selection, controls, range bounds,
independent CPU/GPU spike retention, filtering and reflow at four font scales.
All 102 ImGui symbols used by the presentation module were checked against the
installed BeamNG Lua bindings. These are offline checks; native visual and mouse
acceptance will be performed when the separately requested playtest is updated.

## Native thread crash investigation (#687)

The report contains `PyEval_SaveThread` with no current thread state after a
long Windows drive. The full crashing-thread stack and extension list were
lost. The launcher now retains two previous logs; that part is already fixed.
There is no established native call site or reproduction of the fatal error.

`tools/stress_native.py` supplies an isolated, bounded workload and durable
crash evidence. It does not start BeamNG, connect to a server, use downloaded
map data or read/write the player's cache. It does not change runtime code.

After building the required native module:

```text
python tools/stress_native.py --out build/native-stress-cpu --seconds 60 --workers 12 --cycles 3
python tools/stress_native.py --out build/native-stress-gpu --seconds 60 --workers 12 --cycles 3 --gpu
python -m unittest discover -s server/tests -p test_native_stress.py
```

Use a new output directory for each run. Existing paths are refused.
CPU mode explicitly disables the GPU. `--gpu` requests the GPU BC1 path and
fails if no GPU is available; it is not a silent CPU fallback.

Each cycle starts a fresh Python process and runs independent worker-owned
inputs through grid interpolation, raster compression/decompression, a frame
transform and CPU BC1 encoding. GPU mode adds GPU BC1 encoding. Analytic grid
values, round-trip bytes, identity coordinates and repeated encoding bytes
are checked after every call. This checks concurrency consistency; it does
not replace each kernel's independent correctness tests.

The output contains:

- `report.json`: completion status, exit codes, timeout flags and checked-call counts;
- per-cycle `stderr.log`: Python fatal-error dumps for all threads, or ordinary tracebacks;
- `metadata.json`: Python/NumPy/native versions, the loaded binary's SHA-256 and GPU identity;
- `progress.json`: a bounded once-per-second snapshot of thread IDs, current calls and completed counts;
- `result.json`: written only after every worker finishes and has checked every workload.

The parent enforces a deadline with initialization/cleanup allowance and
kills/reaps its own child on timeout or interruption. A fatal exit, timeout,
missing/corrupt result or incomplete cycle set cannot pass. It does not
terminate unrelated processes. Failed runs retain their diagnostic files.

A successful stress run means only that this workload completed on the
reported binary and machine. It does not establish that #687 is fixed, cover
every native kernel, or replace the original long-drive/teleport test.
When the original crash happens again, attach `server.log.1` before another
two launches rotate it away, together with this tool's report if it reproduces.

Local validation on Windows x64 / Python 3.10.11 / NumPy 2.2.3, native 158
built in Release with MSVC 14.44: three fresh CPU processes (12 workers,
30 seconds each) completed 38,476 checked rounds in total. Two fresh GPU
processes (four workers, 10 seconds each) completed 17,431 checked rounds
with a GTX 1660 SUPER using Vulkan. Every round exercised all selected
workloads. Six supervisor regressions passed, including fatal exit, missing
and corrupt results, timeout and preservation of existing output.
The original fatal error was not reproduced. These are reliability checks,
not gameplay or performance measurements.

## Streaming ownership and bounded outgoing traffic

## Reproduced defect

On `8ebb6268`, closing a connection releases its pooled file holds even though
the game can retain its objects. A second client can then overwrite the same
`slot_00000.cdae` before the first reconnects. The existing post-hello allocation
check cannot protect that disconnected interval.

`test_stream_reconnect` reproduces this using real loopback TCP connections and
temporary hard-linked/copy-backed shape files. The first regression fails on the
unchanged baseline: the second client's replacement uses the first client's
still-held path. No map provider or BeamNG process participates in this test.

## Ownership contract

`server/streamleases.py` stores a game's resource ownership independently of its
current transport. New connections negotiate these additive Protocol 4 fields:

| Direction / field | Meaning |
| --- | --- |
| Mod hello `streamLease: 1` | Supports resumable game ownership |
| Server hello `streamLease: 1`, `leaseId: string` | Server-issued opaque ownership token |
| Mod hello `leaseSession`, `leaseId` | The server session and ownership token being resumed |
| Mod hello `slotSession`, `slotsHeld: [[slot, serial], ...]` | Complete held-slot snapshot for that session, including instances waiting to spawn/delete |
| Mod hello `held: [anchorId, ...]` | Retained anchors of that session, including the current anchor |
| Mod hello/pose `sessions: [sessionId, ...]` | Prior server folders whose files are still referenced |

The mod keeps the ownership token in its network module across transport and
scene resets. Server restarts issue a new token in their new session; older
session folders continue through the existing `sessions` mechanism. Connection
events remain FIFO behind already-received tile messages, so a snapshot includes
those messages' pending objects rather than prematurely releasing their slots.
Each new transport must complete its hello before poses/world requests are
accepted; stale scene state cannot start streaming ahead of that reconciliation.
Incoming hello/connect events carry local transport-generation metadata in a
weak-key table. A delayed hello can preserve the old objects' ownership token,
but cannot make a replacement transport ready or rewind its completed handshake.

A reconnect validates the whole snapshot before changing the owner. It replaces
the old connection, atomically publishes the new slot dictionary, and releases
only the omitted holds belonging to that game. Missing/malformed resumptions
cannot clear the previous owner. Empty Lua arrays encoded as `{}` are accepted.
An old connection's late acknowledgements, sends and final cleanup cannot release
or alter the replacement's ownership. Holds by another game remain independent.

EOF retains slots, held anchors and adopted session-folder claims. Pooled far
tile owners, including anchor-independent global far tiles, remain in the file
cache's in-use set. Normal connected anchors do not pin every tile in that
anchor: idle, unheld cached tiles remain eligible for reclamation. Mutable state
is changed on the event loop; tile workers only read the registry. No registry
lock is held while entering the material pool's lock.

There is deliberately no timer which assumes that an unresponsive game deleted
its objects. A game which never reconnects can retain its holds until server
shutdown. Clients without the new capability are protected conservatively but
cannot reconcile their detached lease; repeated legacy reconnects can retain
additional resources until shutdown. Full resumable behavior requires both the
updated mod and companion. This does not repair ownership in an older server.

## Outgoing traffic limits

The mod retains at most 8 MiB / 1,024 encoded outgoing frames. The memory count
includes the already-sent prefix of a partial head frame, which remains allocated
until that frame completes. Partial writes preserve FIFO and framing. The queue
uses head/tail indices and drops completed strings rather than shifting all
entries on every write.

All sends share a limit of 256 KiB and 32 socket calls per update, including
messages queued by callers after that update. Socket operations remain
non-blocking. The network profiler exposes pending bytes, retained bytes and
queued message counts. A fatal write/queue overflow returns false and closes the
transport; its complete reconnect snapshot reconciles any acknowledgements lost
with the outgoing queue. A new stream never receives a previous partial frame's
tail.

The companion bounds each transport's pending JSON write buffer to 8 MiB. It
aborts an overflowing/replaced transport rather than waiting indefinitely for a
blocked peer to drain it. The game's resource lease remains reserved. Connection
cleanup cancels and awaits its owned tasks; running shared tile producers keep
their existing separate ownership protection.

These limits concern pending encoded traffic. They are not total process-memory
limits: temporary JSON encoding, kernel socket buffers, decoded incoming messages,
map caches and engine objects have their own lifetimes. This change does not add
route segmentation, increase pre-cache capacity or guarantee that remote map data
arrives faster than a high-speed vehicle.

## Reproduction and acceptance

```sh
python tools/run_tests.py test_stream_reconnect test_tile_ownership test_matslots test_connection_cleanup test_world_cache test_demand test_prefetch_chain --par 3
python tools/run_lua_tests.py test_net_backpressure test_core_stubbed test_core_robustness
# Longer offline reconnection soak (PowerShell: $env:BNE_STREAM_SOAK_CYCLES='1000'):
BNE_STREAM_SOAK_CYCLES=1000 python tools/run_tests.py test_stream_reconnect --par 1
```

The normal regression uses 128 sequential file replacements/reconnections. A
separate run completed 1,000 cycles with one active game lease and at most two
pooled slots. Each prior file remains unchanged while held. After final release
and EOF there are zero leases, zero waiting slots and two reusable slots. This
establishes bounded ownership in that workload, not a bound on process RSS or
every world-cache entry.

The Lua socket fixture delivers 10,000 ordered frames and also covers blocked,
partial and fatal writes, the byte/message caps, frame budgets and preservation
of the token. Core scene/reconnect tests verify the actual outgoing hello and
the connection-event ordering requirement. Python cases cover overlapping
connections, lost acknowledgements, malformed snapshots, independent games,
global tile cache retention, old session folders and companion buffer overflow.

Validation is offline on Windows/Python 3.10, with LuaJIT/Lua scene stubs. It does
not establish driving frame times, geographic loading lead, collision behavior,
Linux runtime behavior or resolution of native game crashes. The manual drive, teleport, multiplayer and reconnect checks remain required in BeamNG.

Recorded validation on Windows / Python 3.10.11:

- 331 targeted Python tests across 13 modules: 325 passed, six optional checks
  skipped (five external-location gas-station checks and the legacy command-line
  LuaJIT check; Lua modules were separately run through Lupa). This includes all
  53 server-session tests, 32 protocol-agreement tests and 14 reconnect cases.
- 93 Lua modules passed. The backpressure fixture has 48 assertions, including
  the delayed hello/connection-generation cases.
- 1,000 real loopback reconnections completed with at most two pooled slots and
  one lease; final release left zero leases/waiting slots and two reusable slots.
- 39-module Python foundation run: 37 modules passed. `test_cache` retains two
  pre-existing Windows symlink privilege errors; `test_process_lifecycle`
  retains three pre-existing `guard.json` fixture timeouts. The full foundation
  gate is not green on this machine.
- Player and BeamMP packages built; the player archive contains the exact new
  server module and Lua transport sources. No release was published.

The existing mesh drive test now snapshots its selected set on the server's
event loop. Reading `focus` on the test thread could otherwise observe the new
pose before its selection finished, incorrectly treating a changing step as
quiet. This changes the observer's synchronization, not the streaming selector
or the expected coverage/swap assertions.

## Raw land-cover class reuse across physics blocks

The broad `landcover` stage includes classification, slope/material selection, underwater overrides and road
inputs. An isolated profile of 1,048,576 points with already decoded WorldCover inputs on the i5-10600 found
raw `Surface.classes` at 172 ms median: warp 107 ms and raster sampling 33 ms in the instrumented pass. This
does not attribute the entire observed 835 ms landcover stage to this sampler.

`ClassGridCache` (native API 172) retains only raw classes in 64 x 64 sample chunks of the exact physics
lattice, up to 8 MiB of class samples plus small identity/entry metadata. It recomputes missing points with
the existing sampler. Frame, lattice spacing and warp changes invalidate the namespace. Immutable decoded
rasters contribute weak identity tokens: replacement/reload invalidates entries without pinning raster data
outside MapData's own memory budget. Source sets are conservative for the full block; changing that set can
cause extra misses, which favors correctness over hit rate. Missing coverage is never retained. Polar and
antimeridian blocks keep uncached sampling. Plans are independent and stale generations cannot repopulate
a cleared cache. Returned arrays and input arrays do not share mutable storage with retained samples.

Only raw WorldCover classes are cached. Slope, lawns, water-bed and road overrides still run on the current
block. No plan/facts format change: focused regressions compare raw classes, final material indices and `.ter`
bytes across moves. The source rasters are immutable by MapData's contract; callers cannot mutate them in place.

### Measurement on Windows

Core i5-10600, Python 3.10, Release MSVC earthfast 160 (the measurement build; the code is unchanged since), benchmark process restricted to logical CPUs 6..11.
Nine alternating pairs per route, each route nine 1024 x 1024 blocks. Every measured cached pass starts empty;
one warmup per consumer is excluded. Coordinate generation and output checks are outside timing. The same
native binary serves both consumers. Inputs are already decoded, either seeded synthetic rasters or independent
copies of six WorldCover cache files (no live cache/server, downloads, sea/road work or game running).

| Input / route | Original route ms | Cached route ms | Change |
| --- | ---: | ---: | ---: |
| Synthetic, straight | 1581.4 | 585.9 | -62.9% |
| Synthetic, diagonal | 1550.6 | 838.8 | -45.9% |
| Synthetic, turn/revisit | 1553.6 | 318.5 | -79.5% |
| WorldCover, straight | 1583.3 | 572.4 | -63.8% |
| WorldCover, diagonal | 1536.3 | 1005.0 | -34.6% |
| WorldCover, turn/revisit | 1546.9 | 683.6 | -55.8% |

All measured paired route totals favor caching. All 486 measured cached grid hashes match their uncached
references across these datasets; the unit tests also compare arrays and terrain-file bytes directly. Sample
storage peaks at 1.56..2.88 MiB in these routes. These numbers measure this sampler, not the whole terrain
pipeline or gameplay FPS. A cold isolated block can incur cache-setup overhead; the cold fill is included above.

Reproduce from a source checkout without network or the player's cache:
`python tools/benchmark_class_grid.py --pairs 9 --out build/class-grid.json`.
`--inputs` accepts standalone `z_x_y.npz` snapshots; missing coverage fails before measurement.

## Scope

This is a server-side speedup of one stage of a physics block's build (its raw land-cover sampling). It does
not change the in-game terrain move itself: a manual A/B drive at Sarreguemines showed the same stutters, whose
frames are the engine's own terrain-file application and its render work, outside this stage.
