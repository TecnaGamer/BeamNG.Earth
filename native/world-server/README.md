# World server core

This library supplies the shared server code for the Rust migration in [#1809](https://github.com/TecnaGamer/BeamNG.Earth/pull/1809). It builds separately so that changes to its dependency graph are easy to review. The released application still uses the existing launcher and server. This library alone cannot start a game session.

## Review guide

| Source | Responsibility | What the caller supplies |
| --- | --- | --- |
| `server_flags`, `startup` | Parse options, resolve paths and settings, produce command help | Process arguments, environment and app defaults |
| `worker_init` | Validate the offline worker handshake and plan ordered environment updates | Decoded fields, platform path facts and inherited environment flags |
| `road_levels` | Order road weather requests and decide cache retention | Site keys, prior hits, source availability and active hour |
| `cpu_detection`, `cpu_split`, `placement`, `membudget` | Plan worker placement, cache budgets and memory pressure responses | Hardware and memory observations |
| `road_delivery` | Decide teleport priority, tick eligibility and wet patch order | Frame identity, travel distance, timing and tile wetness |
| `host` | Classify frames, track stream and block ownership, plan queue and retirement work | Socket and worker events, leases, session timers |
| `job_request` | Validate offline surveys, terrain block names and anchor reuse before dispatch | Decoded BNJ1 fields, active block sizes and height steps, prior anchor coordinates |
| `geodesy`, `terrain` | Local coordinate frames, elevation levels, relief surveys, lattice axes and chunk keys, height sampling, quantization and terrain bytes | A validated layout, elevation tiles or tile sources, cancellation and output buffers |
| `late_areas` | Group connected road changes and select affected blocks and tiles before publishing new terrain | Cell keys, links, degree boxes, projected block bounds and geotile extents |
| `road_display` | Resolve shared road coverage, delayed hourly levels and swap grants | Vehicle and camera patches, held tiles, sampled levels and the last presentation |
| `tile_search` | Snap nearby tile queries and expand their radius | Anchor, local pose, radius and grid spacing in metres |
| `staging` | Publish completed files and sweep stale staging files | Trusted application paths and a writer |
| `late_changes` | Match roads and decks, sample changed stretches and group the affected ground | Source identity keys, numeric station arrays and projected coordinates |
| `road_sites` | Plan road weather samples and classify cacheable sites | Tile centres, five heights, surface class and read completeness |

A worker can share an `Anchor` across terrain jobs. Only a successful z10 survey is cached, so a cancelled attempt or missing tile can be retried. A completed survey retains the height quantum and releases its working grid. A ground query outside the supported resident coverage returns an error to the provider. The provider decides whether to use another source. Treating a cache miss as zero metres would create false ground.

`tile_ownership` assigns points in a geotile frame. Supply the frame origin, tile key, zoom and edge margin in metres. Only points in the uncertain band need the inverse geographic projection.

## Dependencies and system calls

The only external crate in the Linux and Windows dependency trees is `libm` 0.2.16 (MIT), pinned to the same version as the existing map kernels. Its archive checksum matches `Cargo.lock`. The crate supplies deterministic mathematical functions, including architecture-specific square root and fused multiply-add paths. Its build script selects compile-time features. It has no network or storage role in the application.

`host/pool.rs` reads process CPU time using Linux procfs and the system clock tick rate, or Windows query-only process handles and GetProcessTimes. File publication uses the Rust standard library. The core has no interpreter, Python bindings, game scripts or network client. The executable host, bundled adapters, native dependencies and distribution runtimes still require separate review.

## Verification

From this directory with the locked dependencies available, run the following.

```sh
cargo tree --locked
cargo fmt --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo check --locked --all-targets --target x86_64-pc-windows-msvc
```

The Windows target check verifies compilation. Runtime checks still require a Windows machine. The native host integration also exercises framed TCP sessions and compares the cached terrain output with the development server.

## Player gravity

The offline launcher uses WGS84 normal gravity from the player's pose when `--gravity on` (the default). The host uses the original anchor even for a delayed pose after a rebase. It measures movement from the last delivered position and sends a new reading after more than 2 km horizontally or more than 200 m vertically. A repeated hello on the same connection repeats the last reading. Use `--gravity off` to suppress both. The default offline route uses the normal formula while the converted EGM2008 model is missing. If both egm2008_rowmajor.npy and egm2008_rowmajor.json are in the gravity cache, a dedicated thread prefers matching derived tables and otherwise uses the converted rows. It checks for newly installed data while players move. A read failure falls back to normal gravity for that session. The worker never downloads data or writes model files.

## EGM2008 tables

The field evaluator accepts fully normalised coefficients through the Tables trait. Derived reads the NumPy v1 files in a trusted local egm2008_model_v1 folder. Raw uses the four converted row-major arrays in egm2008_rowmajor.npy directly. Both readers operate on one degree at a time. The latter builds recurrence terms while streaming and reproduces float32 table rounding before the double-precision sums. No NumPy or Python runtime is needed. The cache formats come from server/gravity.py. Keep the original coefficient source and attribution with any distributed data.

## Provisional road heights

`terrain::roads` accepts resolved feature specifications, each feature's full geographic bounds and the on-ground polylines in longitude and latitude order. The native caller must split out bridges and tunnels first. Supply the footprint of the sampled block to `corridors`. It applies a 160 m margin, takes the first nearby specification for each ID and projects only retained parts at zero geodetic height. It preserves input order across map cells.

`policy::Policy` supplies the smoothing, shoulder width, junction priority and profile settings for each road. An absent street context and an explicit street with no attached sidewalk have different effects. Set the typed fields from startup configuration and skip the call when provisional roads are disabled. `flatten_grid` operates on the original south-first heights before surface classification and quantization. Use regular axes with equal positive spacing. No Python object crosses this API. The kernel is shared with the development extension via its Rust source file.

### Grading a block from decoded map layers

1. Build a `roads::layer::Input` from each decoded map cell. Keep the original row order, IDs and complete coordinates. Call `prepare` with the location lookup, or `prepare_with` to include home-cell lane evidence. Resolve `ground` with the block's urban cover provider. Hosts supplying neighbouring flow corrections and regional votes can use `ground_with`.
2. Create a `roads::preview::Preview` for the active policy. Append each prepared layer with `append_preview` in source order. Use the map's level spans for a quick preview, or supply refined spans once available. A bad layer returns an error without retaining partial geometry. Retain the prepared layers while the preview borrows them.
3. Call `terrain::resident::Tiles::preview_block` in the requested frame. The preview can be reused for adjacent blocks. Bounds and duplicate IDs are evaluated anew for each block. The returned statistics give the changed sample count, maximum change in metres and joined road ends. Empty previews take the regular streaming path. Nonempty previews keep one full unquantized height grid for sampling profiles and blend the roads before choosing the base and height quantum.

The host supplies decoded map cells, decides when to replace provisional blocks and schedules the later graded road plans. This API alone does not enable roads in the offline launcher.

### Measured widths

The provisional path mirrors dev's unmeasured specifications. For detailed street geometry, use `Prepared::measured_cached` with a `wall_cache::Cache` and a source for missing building cells. Construct a separate cache for each map release, tile source and building selection policy. The budget covers resident segment and spatial index buffers. Active requests may retain evicted entries. Never persist a resolution with `complete == false`. A later request should retry the original map source. The optional disk store reads and writes only v4 wall arrays and reconstructs its index in memory.

### Bridge and tunnel tags

For a map-only preview, supply `TaggedFeature` values to `tagged_corridors`. The server filters duplicate and distant features before classifying the retained tags. It cuts out bridges and tunnels before flattening. Features without active tag ranges use the original coordinate slices. Keep the full source bounds even when the ground pieces are short. This path mirrors the quick map-only split. It does not perform lidar or grade inference.

Use `levels::Tags::classify` for ordered off-ground spans. The input fractions refer to each ring separately. Pass source-way intervals in `ways`, and preserve the original level text, including the decimal precision of float32 values. Exact local level boundaries can split a bridge into separate decks. Use `levels::parts` with original and refined span lists to derive the same per-piece identifiers across cells. The returned keys fall back to ordinal indices on collisions or out-of-range integer identifiers. Only the first two coordinate columns are used. Inputs should be finite longitude and latitude pairs.
