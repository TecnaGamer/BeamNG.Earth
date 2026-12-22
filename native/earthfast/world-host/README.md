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

## Dependency review

The normal Cargo dependency trees for x86-64 Linux GNU and Windows MSVC contain no interpreter or binding crate. Inspect each target using `cargo tree --locked --edges normal --target TARGET` in this directory. The host lockfile uses the same package versions and checksums as the integrated server workspace. The dependency purposes are as follows.

| Components | Purpose and boundary |
| --- | --- |
| serde, serde_core, serde_json, memchr, itoa, zmij | Decode bounded game frames and serialize replies |
| getrandom, cfg-if, Linux libc | Obtain OS randomness for lease IDs |
| libm | Deterministic coordinate transforms and zoom selection |
| png, image-webp, byteorder-lite, bitflags, quick-error | Decode the supported elevation raster formats |
| crc32fast, fdeflate, flate2, miniz_oxide, adler2, simd-adler32 | Check and decompress PNG data |
| zstd, zstd-safe, zstd-sys | Read compressed elevation cache entries and session recordings. The bundled Zstandard library is external C code under BSD-3-Clause. |

The two miniz_oxide versions are transitive requirements of the PNG stack. The archive checksums matched the lock file for all 44 cached external packages, including build and test tools. The remaining entry, r-efi 6.0.0, is absent from both target dependency trees. These checks cover this host library. Final binary inspection, runtime licenses and in-game checks remain release gates.
