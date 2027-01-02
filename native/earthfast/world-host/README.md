# World session host

This integration crate handles game connections without Python. It depends on the native transport and the shared world server library. The production launcher still needs a world backend that runs the workers, serves terrain and owns the files.

## Ownership and polling

Bind a `Server<World<B>>` on loopback. Supply the backend's service description and the current pool and terrain inventories. Call `poll` from one host thread. Route worker completions through `Server::send` with the original connection ID. A blocked connection can resume after draining. A disconnected ID cannot be reused.

The first hello assigns a lease or resumes one with a complete snapshot. The greeting is serialized directly into a bounded frame. An overlapping reconnect retires the old socket before dispatching its remaining messages. The backend updates stream trackers in `negotiated`, handles requests and queues released files and pool indices. Lease IDs use the operating system random source through getrandom 0.4.3, already pinned in the workspace lockfile.

## Session maintenance

Register earlier session directories discovered by the storage backend using `track_session`. Only registered names may be adopted. The backend queues marker updates in `adopted` and the last explicit release in `relinquished`. Keep filesystem and process probes off the host thread.

Every 30 seconds, apply one sweep at a time.

1. Call `game_check(Instant::now())`. If needed, ask a worker whether the game exited. Pass the check to `begin_sweep` only after confirmed exit. For a running game, an uncertain result or no probe, pass `None`. A socket generation change invalidates the old probe.
2. Call `begin_sweep(Instant::now(), exited)` on the host thread. Ordinary disconnected leases get 900 seconds to reconnect. An installed terrain pin also requires a confirmed exit or a complete release from the game. The last detached claim starts a new 600 second grace period for earlier session folders.
3. If returned, run the scan on a worker. It renews markers every 60 seconds and rechecks their ages after directory walks. Submit successful results to `finish_sweep` on the host thread. Queue only its returned inventories for deletion. A failed scan can be retried on the next sweep.

## Local checks

Run `cargo test --locked --manifest-path native/earthfast/world-host/Cargo.toml` from the repository root. Integration tests use loopback TCP with synthetic providers. They cover framing, stream changes, ownership and reconnects during cleanup. They do not start BeamNG or create release packages.

## Pinned elevation cache

Workers can construct `elevation::mirror::Window::pinned` with the decoded directory for a single release, ground filter and regional override set. Supply the directory just above zoom, the distinct cell budget in MiB, and the Unix timestamp for this job. Each decoded 512² cell costs 1 MiB. Decoder scratch space, filenames and the block grid have separate memory costs. Keep a shared window only for jobs with matching settings. Tokened endpoint sessions must use the provider's answer ledger and skip this cache.

Use `tiles()` with the existing worker survey or block sampler. A coordinate is opened on first use. Concurrent samples reuse the same pixels. A missing, damaged or expired entry returns the sampler's missing-tile error. Fetch new inputs through the provider and use a fresh window after a miss. The host performs no network calls or cache writes on this path.

## Anchor lifetime and ground requests

The session thread reserves a new ID with `resources.anchors.begin` before dispatch. Pass the returned shared anchor to the worker. Publish the ID only when the result is ready, or abandon it if the request was cancelled. A stale worker cannot republish an abandoned ID. Keep a client pin between publication and commit. When a delayed cleanup becomes due, call `anchors.due`, then `retire_anchors` with outstanding cache and file holds. Recheck while `needs_retry` is true. A resumed lease can still hold a previous anchor.

Call `enable_ground` before accepting clients, passing the worker budget, `World::ground_anchor` and a cancellable provider. Each connection gets at most four running jobs. A saturated request keeps its original receive credit. Results wake the session thread and can only be delivered to the original connection. Disconnecting drops its cancellation token. The provider must bound blocking calls so the server can join its workers on shutdown.

The processed cache provider `elevation::mirror::points` budgets all touched tiles before disk reads. A miss, unsupported polar sample or coverage exceeding the budget must be handled by the caller. Never replace missing data with sea level. Loopback tests cover the dateline, stale sessions, concurrent clients and a slow provider. They exercise the native host without the Python extension. A complete live world backend and release integration are still in development.

## Map views and anchor changes

Call `Request::try_map_view` before queueing terrain. With an active car and a view request it validates the position, replies with progress, and prepares a map frame with a fixed height step of 1/32 metre. The callback can queue background work such as a horizon grid. It must return promptly. A first join still needs terrain. A false result leaves that work to the backend.

For other preparations, pair a connection ID with the sequence from `Preparations::begin`. Parse the request with `prepare::parse`, reserve an anchor, then pin the ID before publishing. Call `end` on every exit. Pass true only when the transport accepted the ready reply. An older worker finishing late cannot unpin the latest reply.

Pass the visible footprints and first block to `Client::activate` at commit. It moves the player, camera and footprints to the new frame before releasing the preparation pin. A player outside the first block moves to its centre with zero velocity. The backend still owns file cleanup, job scheduling, load priority and the game notification.

## First terrain from a local cache

This path handles initial joins and declared teleports with file tickets, no masks, no imagery and no airport or road modifications. The backend opts in only if those conditions hold and provisional terrain is enabled. Sessions tied to a provider answer ledger must use the provider. Remote fetch, grading, repainting, refinement and launcher integration remain separate work.

1. Create one `world::revision::Session` per new game output folder. The directory must be an absolute UTF-8 path ending in `temp/beamngEarth/<session>`. Keep the allocator across all the workers for that folder.
2. Call `Request::begin_raw_first` after routing map views. None leaves the request with the regular backend. Submit a returned job to a bounded worker or use `First::cancel` if the queue refuses it. Return every completion to the same server.
3. Supply `First::build` with the session, cancellation probe and an `elevation::mirror::terrain::Cache` scoped to a single release and filter. A pass reads a tile when a projected sample first needs it. A four MiB budget, the smallest allowed, holds four 512² decoded float tiles at once. A pass that touches more drops the least recently used one and reads it again if needed. The survey releases all its tiles before the fine pass. Account separately for the decoder, grid and output. A missing tile fails the job. Never publish a partial grid. If the `Roots` have a `Supply`, `first_pool::Pool` first looks whether all tiles of the survey and the block are on disk. If not, the job gives its worker back and waits on one of 16 more threads, without a decoded tile. Then it queues again. A tile that it did not foresee costs another wait. `Pool::busy` counts the jobs that do not wait.
4. Inspect `Completion::error` before finishing. A ground point outside the block is read from the same elevation cache. The join fails only if that cache does not reach it. This limited backend sends a terminal error on failure. Use `Server::finish_raw_first` on the session thread, with the climate class of `Completion::coordinates`, and retry only returned blocked completions after draining. Until then call `Server::report_preparing` after each poll: it sends the `anchor_progress` that is due. Keep the centre of a successful publication for commit and graded refinement. The host tracks file tickets until release or lease cleanup. The backend queues filesystem cleanup for the paths returned to `released`.

After activating a terrain anchor, `Request::begin_follow` accepts a same-client request for another block. The frame remains alive through its worker reference. The same pool handles both kinds of job. An anchor request supersedes older anchor jobs, and a teleport also the follow jobs. Call `finish_raw_first` on both kinds of completion. A follow result sends the flat `terrain_ready` packet and returns no new anchor. A change of active frame or an unload suppresses stale results. Save the installed centre with `Request::commit_follow`. Independent tickets protect the game files during the swap.

The physics grid is south-first. Each signed height code distinguishes exact rounding thresholds from the intervening values. For up to 32 adjacent samples within a 16 metre span, the final output buffer holds 16-bit differences from the local minimum. Steeper groups retain separate signed upper halves. Quantization rewrites the same buffer in place. The extrema remain double precision. An outlier beyond 500,000 metres switches the remaining rows to doubles. The PNG writer reverses the rows one at a time and writes 16-bit big-endian heights. The Torque v9 writer keeps the original row order.

The integration fixture uses dev 8c09ea1, a constant 1500 metre source, a 1024 metre block, square size 1, a z10 survey and z15 heights at the equator and prime meridian. It checks the full Torque file, the decoded PNG and the ordered ready reply after replacing the session name. PNG compression bytes can differ. A separate socket test covers cancellation, overlapping preparations, another client connecting during a build, commit and ticket release.

## Dependency review

The normal Cargo dependency trees for x86-64 Linux GNU and Windows MSVC contain no interpreter or binding crate. Inspect each target using `cargo tree --locked --edges normal --target TARGET` in this directory. The host lockfile uses the same package versions and checksums as the integrated server workspace. The dependency purposes are as follows.

| Components | Purpose and boundary |
| --- | --- |
| serde, serde_core, serde_json, memchr, itoa, zmij | Decode bounded game frames and serialize replies |
| getrandom, cfg-if, Linux libc | Obtain OS randomness for lease IDs |
| libm | Deterministic coordinate transforms and zoom selection |
| png, image-webp, byteorder-lite, bitflags, quick-error | Decode elevation rasters and encode 16-bit terrain PNG rows |
| crc32fast, fdeflate, flate2, miniz_oxide, adler2, simd-adler32 | Check, compress and decompress PNG data |
| zstd, zstd-safe, zstd-sys | Read compressed elevation cache entries and session recordings. The bundled Zstandard library is external C code under BSD-3-Clause. |

The two miniz_oxide versions are transitive requirements of the PNG stack. The archive checksums matched the lock file for all 44 cached external packages, including build and test tools. The remaining entry, r-efi 6.0.0, is absent from both target dependency trees. These checks cover this host library. Final binary inspection, runtime licenses and in-game checks remain release gates.

## Reusing adjacent heights

The offline pool can opt in to one shared window of immutable 256-sample strips. It stores height codes before the block base and quantum are applied. Each writer converts just the rows it needs in the correct direction. Asking for a contiguous slice explicitly materializes the whole grid once. Neither file writer needs that slice.

The window keeps a weak reference to the exact anchor. A busy window allows another worker to build independently. The pool discards expired data and compares every retained compressed input with a fresh, age-checked read before reuse. It also drops the window on cancellation, excess retention or source overflow. Up to 16 source records and 3 MiB of compressed payload fit within the 14 MiB retention allowance. Exceeding the tile budget across old and exposed sections triggers a fresh pass when overlap was used. An unavailable required tile still fails the request. Use a pinned, immutable processed mirror throughout the session.

For a retained chunk at least 32 samples across, the worker checks the largest local difference after projection. When every group fits in four bits and the row width is even, it stores two differences per byte. Differences up to 255 use one byte each. Steep chunks and extreme heights stay in their original representation. These choices preserve the complete signed height codes and allow each output row to be read independently in either direction. Memory savings depend on local relief.

## Local provider recovery

The default `Roots` implementation reads only the processed directory. A release-aware caller can opt in per tile through `raw_directory`. Missing processed tiles, original files and processed files are distinct states. The job revalidates the selected body type and content before reusing a height. The original buffer shares the same retained source allowance as processed tiles. The decoder accepts bounded native-size provider images. The elevation worker skips an unresolved coarse source classification and leaves regional corrections to the processed cache. The worker never treats a missing source as sea.

## Optional snow pack reader

The `snowpack-reader` Cargo feature enables the shared v1 index, manifest, shard and snow field kernels in the host without Python or NumPy. Use `parse_index`, `parse_manifest` and `decode_shard` with the original bytes, size limits and parent references. Use `Shard::decoded_bytes` for the shard and its owned buffers. Container overhead and any copies remain the caller's responsibility. `Cell::point` returns the ground and ten road rows at one hour and site elevation. It preserves depth history and six hours of forecast lookahead. This feature does not select or fetch a pack for a server.

The offline pack builder includes the observation bands and calendar source files in its kernel identity. Start a fresh build after this change. An older private carry is incompatible. Published v1 packs retain the same wire format. In a workspace that already includes world-host as a member, record the existing zstd dependency on the host in the parent Cargo.lock.

## Indexed terrain revisions

The worker can pass a south-first material grid to `world::revision::Session::publish`. Optional tunnel holes affect only the Torque file. The fallback masks keep the original pixels. The ticket owns the heightmap, Torque file and every advertised mask until release. Reserve up to `Session::MAX_PATHS` for arbitrary surfaces before starting a job.

The writer emits only the slots used by this revision, including the replacements reserved for lawn, snow and deep winter. Filenames use stable global material IDs. Both the file and the game message use the same compact slot order with dirt last. A future texture or snow update must map global IDs to these files and skip unlisted slots. Existing Python rewriters expect a dense array and cannot be used on these revisions.

The 8 by 8 regression test exercises a lawn, bush, hidden snow sample and a cancelled publication. An offline comparison against dev 8c09ea1 also checked 30 synthetic blocks, all 21 material IDs, the ordered terrain payload, exact Torque bytes, decoded heights and all 87 advertised masks. This covers publication after classification and folding. The existing raw worker still requests the single dirt material.

The opt-in `Session::with_slopes` worker now supplies rock and dirt indices from unquantized rows. The launcher reserves four names per job with `job_paths()`. If a previous file cannot be removed after a later write fails, the worker returns that name with the failed completion so cleanup can retry. Standalone publication callers remain responsible for their private scratch directory.

## WorldCover cache and ground classification

The optional `worldcover` feature is enabled by the cached launcher. Use a trusted stable cache root. The reader accepts local regular files below `mapdata/v2/worldcover/v200-2021/landcover/14/X/Y.npz`. It recognizes NumPy's stored and deflated archives including forced ZIP64 local sizes. It verifies local and central records, member lengths and CRCs before interpreting unsigned bytes, scalar JSON metadata and the missing flag. Only the expected members qualify. No Python or object arrays are loaded.

Each file is limited to 512 KiB. Raster shape and georeferencing must agree with the z14 window. One job can touch 512 cells and retain up to 8 MiB of decoded pixels. An absent or invalid file gives class zero and an incomplete snapshot. A persisted missing marker is a complete empty cell. These decisions expire with the job. No source cell survives the projection pass.

The worker warps only the raster lookup. Climate and lawn decisions use the original coordinates. Each projected height feeds a two-row slope buffer before quantization. The output byte holds the slope flags and coastal flags before becoming a material index. Folding uses a bit per sample plus a queue of 32-bit indices only when sample replacement is needed.

The build script encodes raw arid-class transitions from the existing Beck grid separately from coastal weather votes. Direct dependencies crc32fast 1.5.4 and flate2 1.1.10 with its Rust backend already belong to the PNG dependency tree. There are no added packages or external processes. The test fixture `native/launcher/tests/fixtures/cover.npz` is a synthetic 264 by 264 constant snow cell written by dev at compression level 3.

WorldCover projection uses up to three threads per block including the caller. Each lane holds eight rows of coordinates, offsets and heights. This adds at most 1.875 MiB of band buffers per 2048-square job, excluding stacks and per-row scratch. Only the caller reads WorldCover and consumes rows, including classification and quantization. Each lane reuses the four noise values at the corners of its current grid cell separately for each frequency. The projection shares the first longitude across all bands to preserve the dateline convention.

A helper that cannot start leaves its work to the caller. Cancelling a job closes its channels and joins the helpers. This assumes fixed DEM inputs during generation. Concurrent source changes or a resource failure can affect which error is reported.

## Overture vector tiles

Enable `map-tiles` to decode PMTiles v3 directories and MVT layers without an interpreter. This reuses flate2's Rust backend, serde_json and libm. The existing earthfast extension wraps the same source for development callers. Its NumPy conversions are isolated in the adapter.

* `pmtiles::archive` reads headers and directories, groups ranges and checks byte offsets. Limit individual archive directory lookups and decompressed MVT bodies to 64 MiB each. The low-level unbounded `gunzip` and `parse_dir` helpers are for callers that already apply their own limits.
* `pmtiles::Request::decode` accepts a starting set of tile bodies. Its optional callback receives any additional tile coordinates in order. Return the same number of bodies, using empty bytes for an absent tile and an error for an unavailable source. Inspect `need`, `partial` and `partial_ids` before retaining results. Preserve `columns.sources` for attribution.
* `road_tiles::query` assembles the first batch of up to nine transportation tiles and follows features out to six tiles in up to eight rounds. Pass an immutable archive identity including the release, theme and ETag. An empty identity disables decompressed tile sharing. The process cache holds up to 4,096 tiles and 64 MiB of tile and key buffer capacity, excluding metadata and active queries.
* `road_tiles::map_only_preview` takes ordered references to decoded columns. Its result borrows source coordinates and IDs, and can be used with `Tiles::preview_block`. Supply existing urban cover when available. This path does not join supplemental OSM attributes, sample lidar or imagery, or load live map data by itself.

### PMTiles archive source

With `map-tiles`, open a local `map_bytes::FileSource`, a byte slice or a `map_bytes::RangeSource` using `map_archive::Archive::open`. Give each immutable release and theme its own reader. The range callback must cap the body during transfer and return HTTP 206, the ETag when supplied and the requested bytes. A changed ETag invalidates the reader, including cache hits. Drop it and open a new reader. Missing validators cannot establish freshness. Mirror selection and network transport are external to the reader.

* `locate` returns absolute offset and length in request order with `None` for absent keys. `shared` returns reference-counted stored bytes and `tiles` returns owned copies. Both represent absence with empty bytes. `roads` runs the transportation query and keeps decompressed data local to the call.
* Reuse the first 16 KiB for directories or tile bodies when possible. Merge adjacent reads across gaps up to 64 KiB into at most 8 MiB. An individual entry may require up to 64 MiB. The root and each decoded directory table have a 16 MiB limit apiece, separate from the 64 MiB limit for inflated directory bytes.
* By default each reader retains at most 256 leaves and 16 MiB of leaf buffers, plus 4,096 stored tiles and 24 MiB of tile buffers. Use `with_limits` to reduce these budgets or zero to disable either cache. `cached_bytes` reports buffer capacity, excluding the root, prefix, bookkeeping and any active request or references held by callers. `clear` drops both caches and leaves the current header and root in place.

### Overture layer queries and offline cache

With `map-tiles`, `map_layers::Layer` selects the MVT layer, ordered text, numeric and boolean columns, clipping policy and source attribution. The default themes provide roads, connectors, road routes, buildings, building parts and places at zoom 14. Use base layers water, land use and infrastructure explicitly. Their zoom 13 data omits some small features. Keep the existing parquet fallback for full base coverage.

* `map_layers::prefetch` groups a list of (cell, layer) requests by theme, removing overlapping keys before range planning. Point layers request one tile. Other layers start with a clipped 3 by 3 window. The returned plan performs no I/O. Use the matching theme's `Archive::query` or call `Layer::query` with ordered tile bodies. Keep any partial IDs and source counts with the result.
* `map_store::Store::open` accepts a trusted raw cache directory and an existing single-component release ID. The directory layout is `overture-pmtiles/<release>/<theme>/tiles/<z>/<x>/<y>.mvt`. Zero-byte files mark known absences. Missing files and short or oversized reads fail. The store neither creates directories nor contacts a network.
* `Store::query` observes current files. To reuse inflated MVT data across nearby queries, call `Store::batch` against one stable snapshot. Discard the batch before changing files. The cache holds at most 1,024 entries and 8 MiB of buffer capacity, skipping bodies larger than 1 MiB. It stops admitting new data when full. `reads` counts filesystem lookups including empty markers and failed attempts. `cached_bytes` excludes metadata and active query results. No tile data remains in the store after the batch drops.

### Cached road grading

The provisional worker accepts `Session::with_roads(store)` with the `map-tiles` feature. Use a stable snapshot per session and include the transportation release and attribution in the server description. Region selection uses raw sampled extrema and dev point-cell order. The corridor filter applies a 160 m margin after cell selection. Overlapping cells share a batch only for this block. The first nearby eligible feature owns its ID, even when all its segments are above or below grade.

The fixtures under `tests/fixtures/road-*.mvt` are synthetic gzip MVT transportation layers created with the dev test writer. They include a primary and secondary road split at tile boundaries, a residential branch, a gravel track, a below-grade road and an eastern residential road. The remaining cells use empty markers. No downloaded Overture data is included.

## Jobs in a Python worker

`jobs` runs the terrain jobs that are still Python: `jobs::Owner` starts one worker process (`launcher.py --job-worker`, `server/jobworker.py`) and gives it one job at a time over two pipes. `world::first_pool::Pool::with_worker` builds all terrain blocks of a session with it, finished, instead of the native provisional ones. `Pool::with_both` adds one native thread. It builds a raw block if the worker is late or fails, and `pair` decides which block answers the request and which one follows as `terrain_refresh`. Call `Pool::advance` at least a few times a second, because it starts the raw blocks that are due. The launcher uses this with `BNGEARTH_JOB_WORKER`.

- One thread owns one `Owner` and calls `ready` early, then `survey` once per anchor, `build` for each block and `tidy` after each answer. These calls block. The `Control` flags cancel a job or end the wait. All owners of a session use the same `Shared`.
- The host names the files. After `build` returns an error none of them is left, except those in `retry`, which something still held open. After a success all of `Built::paths` belong to the host, also names without a file: up to 23 for each block.
- The worker must own all elevation of a session that uses it: take the height step and zoom from `survey`, and the place from `prepare::parse`.
- A worker that dies, hangs or runs out of memory is replaced and its job repeated once. `Limits` has the times. A worker ends with its host; on Linux one that is frozen does so when it runs again. On Windows a job object for each worker holds the packaged program's loader and the Python it starts.
- `jobs::program` reads the worker's command from the text of `BNGEARTH_JOB_WORKER`. The worker itself never uses the network.
- A running job can ask for files (`jobs::Supply`, up to 16 questions of 64 files at once) and goes on when the host says that they are there. `cells::supply::ForJobs` brings the map cells. If files do not come, the host stops the job and returns `Kind::Supply`, whatever the worker says of it, and does not repeat it.

`tests/jobs` uses a small fake worker. To compare the blocks of a real worker, and whole sessions of the native server, with the Python server's, run `python tools/native_worker_check.py` from the repository root with the server's Python packages installed.
