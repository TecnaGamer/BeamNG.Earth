# Open3DEarth ideas for BeamNG.Earth

Review and implementation plan, 28 December 2026. BeamNG.Earth baseline
`5390f8a389e57c2b0b784ac5d60b52d1aebfb0b2` (dev). Open3DEarth checkout
`9187b1d` plus local work, including the local native/o3e-beamng prototype.

## Where the space goes

The December 23 index on one development PC lists 49.71 GB against a 50 GB cap.
Values are decimal logical bytes. A dated index can include stale entries and
hard-linked files. These figures do not measure physical free space or fleet use.

| Category | GB |
|---|---:|
| Map data | 16.00 |
| Elevation | 13.08 |
| Imagery | 9.16 |
| Graded terrain blocks | 3.63 |
| Sea carving | 2.10 |
| Map data mirror | 1.86 |
| Revisit | 1.79 |
| Other | 2.09 |

11.82 GB across map data and its mirror had the November 18 release in the path.
Of that, 4.31 GB was raw Overture and 2.64 GB raw Overture PMTiles.
November is also the built-in fallback. The [published switch](https://github.com/TecnaGamer/BeamNG.Earth-data/blob/main/cdn.json)
selected December 16 at review time. Use the server's actual release, including
offline and fallback choices. Never treat the 11.82 GB as automatically disposable.

## Evidence and constraints

Two disjoint local samples of 48 records per experiment, in memory only.

| Experiment | Existing bytes | Experimental bytes | Reduction |
|---|---:|---:|---:|
| November to December CIP, sample A | 13,523,137 | 3,118,256 | 76.9% |
| CIP, sample B | 11,364,416 | 1,633,390 | 85.6% |
| Distant terrain, sample A | 9,428,457 | 7,152,850 | 24.1% |
| Distant terrain, sample B | 8,768,742 | 6,718,093 | 23.4% |

CIP uses the previous cell's uncompressed section bytes as a raw Zstandard
dictionary at level 5, plus the new directory. Reconstructed section data matched
exactly. The 80.9% combined saving excludes digests, archive overhead, extra
requests and the cost of keeping full cells. Just 1.44% of unpacked section bytes
matched whole sections in sample A. Four of eleven deliberately wrong bases
decompressed to wrong bytes without a codec error. Check both identities.
The terrain experiment transposed the bytes of each array before level 1
Zstandard, retaining every bit. Its 23.8% reduction is for the sampled far records
only. The implementation's container can change the exact ratio. Neither test
measured frame time, CDN cost or worldwide savings.

Open3DEarth evidence in its own tree

- handoffs/INSTR-1-final.md reports Fells Point L2 at 22.27 MB down to 3.29 MB.
  research/places/instr5/DESIGN_NOTES.md reports 4.71 MB for 33 objects across
  all levels. About 24% was parametric. The rest was predictive mesh coding.
  The whole site still needed 13.30 MB including shared materials and code.
- compiler/instr/FORMAT_V2.md, compiler/web/manifest.py, compiler/web/stitch_cache.py
  and native/o3e-reader cover bounded decoding, digest identity and resumable builds.
  Keep internal build intermediates that use pickle out of download formats.
- native/o3e-beamng/RESULTS.md and CITY.md describe 76 matching scenery files on
  Linux and Windows under Wine in build 55. The standalone test also had a 965 ms
  staging stall. Streaming collision, full city coverage and internet delivery
  still need separate validation.

## Order of work

1. Under existing cache pressure, evict eligible old raw Overture inputs first.
   Preserve saved areas, protected reads, session files, decoded mirrors, elevation
   priority and ordinary offline ordering. Retain compact cells under ordinary LRU
   so they can serve as update bases. No bulk deletion on upgrade.
2. Reorder the bytes of far and fargeo arrays inside built.npz, keeping the pack
   framing, side files, farfin bulk restore and legacy reader. Verify exact dtype,
   shape, array bits, metadata and final geometry. Measure encode and restore on a
   busy Windows PC and Steam Deck before release.
3. Test single-hop CIP updates offline. Bind tile coordinates, base and target
   builds, directory, payload and output to a trusted manifest. Cap memory and
   work, verify before atomic publication and fall back to the full current cell.
   Save that cell independently of its base. Never require a chain of old builds.
   Pin one target across workers and include it in saved-area validity.
   Exercise a same-release
   rebuild, an interrupted write, eviction, offline resume and a corrupt base.
4. Trial versioned declarative instructions with the Rust reader for scenery.
   Start with building shells, facade styles, props and explicit exceptions.
   Reconstruct predictable grid topology and store irregular geometry losslessly.
   The far float32 grid alone cannot reproduce normals or palette coordinates.
   Keep exact collision, grading, seams and road decisions authoritative locally.
   Keep server/decisions.py SCOPE unchanged. Compare Linux and Windows outputs.
5. For popular regions, reuse immutable materials and content-addressed objects.
   Rebuild only dirty regions and dependent neighbours. Keep full cells for new
   visitors. Reuse CIP's Hilbert order, coalesced reads, 32 MB parts, manifest-last
   [publication workflow](https://github.com/TecnaGamer/BeamNG.Earth-data/blob/main/.github/workflows/cip.yml)
   and kill switch. Compare full plus delta storage, requests, cold latency and
   byte savings on repeat visits before choosing coverage. Large BNWT parts had
   costly cold edge misses in [the hosting notes](HOSTING.md).
6. Evaluate route prediction, grouped scenery registration and parent coverage
   until all children are ready. Test shared asset costs, missing geometry, roof
   fidelity, road crossings and kerb continuity independently of file size.

Drafts [2157](https://github.com/TecnaGamer/BeamNG.Earth/pull/2157) and
[2219](https://github.com/TecnaGamer/BeamNG.Earth/pull/2219) touch related files.
Recheck integration when rebasing onto changes to the Rust cache or far workers.

## First implementation and verification

The cache now receives the active map release only for online map sessions.
`Cache.evict` gives older raw Overture and Overture PMTiles data first priority
after the existing eligibility and pin checks. It still rechecks use under lock.
Explicit cache clearing and the cap and free-space triggers are unchanged.

`blockworker._built_blob` writes byte planes under versioned NPZ names and
`_built_from` also reads the earlier arrays. The normal code fingerprint changes
with this server update, so some cached builds will be regenerated. Existing
records are never rewritten in place. In a read-only replay of 96 local far
records the actual pack codec produced 13,868,246 bytes from 18,197,199.
All array bits and all 96 plain CDAE shapes matched at a fixed material and
texture size. This measured the stored record payloads, excluding side files.

`tools/cip_delta.py` is an offline comparison utility. It uses earthfast's
directory parser and Python 3.14 Zstandard. It checks the tile, build ids,
patch digest and both uncompressed content digests, and reconstructs a
self-contained cell. The compressed encoding may change. The first 96 pairs
by hashed relative tile path produced 4,763,166 bytes including patch headers
and a 32-byte digest per patch, versus 24,887,553 bytes for the full cells.
All 96 matched after unpacking. This tool never publishes or installs updates.
The integrated reader and builder are described below. Full cells plus patches increase
hosted storage unless other objects can be retired.

Reproduce the comparison on a machine with those two cached builds using
Python 3.14 from the project environment. Run from the repository root.

```sh
base="$HOME/.cache/beamng-earth/mapdata/raw/cip"
python3.14 -I tools/cip_delta.py "$base/2026-11-18.0/4bfd5eeae3886d66" \
  "$base/2026-12-16.0/201352aeb0de6437" --limit 96
```

The initial focused selection passed 40 tests under Linux.

```sh
cd server/tests
python3.14 -m unittest test_cache_instructions test_cache.LruTest test_cache.PinTest \
  test_cache.ProtectionTest test_far_mask_sidecar.WorkerSidecarTest test_cip.Codec \
  test_farrestore.FarRestoreTest test_revisitpack.PackTest.test_round_trip_and_codecs
```

## Native and CDN integration

The [hosting guide](HOSTING.md#optional-incremental-cip-updates) describes
the package, limits, activation and rollback. The new Rust functions are
optional. Build earthfast from this source before testing. The previous
prebuilt libraries will still read full cells and skip the native tests.

```sh
python tools/build_native.py --fast
cd server/tests
python -m unittest test_cip_updates test_cip test_cdn_planet test_cip_pin test_cippins
```

The data workflow was checked locally using real cached CIP archives. The
Baltimore box yielded 337 patches, 10,565,542 bytes including the index.
The proposed switch is specific to that package. No publishing job ran.
Rebuild native release libraries for each platform before distributing.

### Fells Point in BeamNG.drive, 28 December 2026

A Linux Vulkan game run used a separate profile and offline companion server
for each case. The camera stayed at the spawn near 39.2834, -76.5934. The
server used terrain visuals, a 2,400 m far radius and a 6 GB RAM budget.
Imagery, traffic and weather were off. The virtual display was 1280×720 on
a Radeon RX 7900 XTX. The game reported uncapped update rates. Both runs
started with the same cooked terrain materials, local elevation data and 359
old cells, with the new release absent from the client cache. The local
archive held 387 target cells. Live OSM road-tag lookups were unavailable
in both offline runs. One warm-up and launches that exited before loading
the map were excluded. The incremental run preceded the full run.

| Metric | Full | Incremental |
| --- | ---: | ---: |
| Identical decoded cells | 119 | 119 |
| Cell or patch range reads | 119 | 119 |
| Range payload bytes | 44,440,357 | 7,752,493 |
| Additional index bytes, counted once | 0 | 31,868 |
| Median local single-cell batch time | 4.05 ms | 22.06 ms |
| First anchor observed after level request | 16.95 s | 19.19 s |
| 192 far-field tiles ready | 86.24 s | 85.01 s |
| At least nine road tiles | 91.77 s | 90.02 s |
| Game update rate over the next 15 s | 303.1 FPS | 305.0 FPS |
| Median / p95 / p99 frame time | 3.19 / 4.21 / 4.59 ms | 3.19 / 3.98 / 4.80 ms |

The same 119 cell paths appeared in both caches. Every directory and every
uncompressed section matched. All 119 updates succeeded. Counting one
complete update index gives 7,784,361 bytes, down **82.5%**. This compares
cell payloads with local archive reads. It excludes general archive metadata,
transport overhead and edge behavior. Full cells remain hosted. The local
incremental path spends extra time reading the base, verifying and encoding.
The Lua probe polled state every half second and recorded frame times from
game updates. One stationary sample per mode cannot establish a frame-rate
or loading-time gain. Repeat under real network latency and on a moving
route before expanding coverage.

### CPU optimization and online driving follow-up

The cache encoder now uses Zstandard level 1 for the reconstructed frame.
If the frame would exceed the 8 MiB cell budget, it retries level 3 before
falling back to full delivery. The decoder releases the old dictionary before
encoding and writes the directory and compressed frame directly into the
returned Python bytes. The BCD1 wire format and integrity checks stay the
same. This change affects the local cache only. Prebuilt release modules need
to be rebuilt to include it.

On the same Linux machine, a single-thread replay of the 337 Baltimore patches
used 1,311.74 ms of CPU with the original native reader and 927.17 ms after
the change, a 29.3% reduction. Per-cell median was 3.285 vs 2.319 ms and
p95 was 9.107 vs 6.404 ms. Restored files occupied 89,708,628 vs 94,454,431
bytes, a 5.3% increase over the earlier reconstruction. The original archived
files totaled 84,676,696 bytes. All 337 reconstructed directories and
uncompressed contents matched the complete archive with both readers.

For a local timing sample, rebuild the native module, use two complete cache
build directories and run the reference tool with Python 3.14. It measures
thread CPU time in the native call, including verification and encoding.
It excludes patch creation, file I/O and the independent correctness check.

```sh
python3.14 -I tools/cip_delta.py "$OLD_BUILD_DIR" "$NEW_BUILD_DIR" --limit 337 --native
```

The live switch at test time selected CIP release `2026-12-16.0`. Its latest
build was `201352aeb0de6437`. The switch had no delta pin and the staged
package's URL on the public host returned 404. Both before and after trials
used the actual online companion and live archives. A private test copy of
the companion read only the BCD1 index and patches from the local package.
The test switch pinned the same target and added that package. A deterministic
eighth of the old tile coordinates was omitted from the test caches to
exercise full-cell delivery. Production configuration was unchanged.

### GPS driving results

Four 80-second GPS drives used the same route from Fells Point to a point
at 39.2634, −76.5797. Each started from a fresh cache with the same seed.
BeamNG.drive 0.41.0.0 ran at 1280×720 on CachyOS Linux with Vulkan, an
AMD Ryzen 7 5800XT and a Radeon RX 7900 XTX. The companion had AI navigation enabled and a 2.4 km far radius.
The game had no extra traffic. Imagery and weather were off. Sampling
started after the vehicle exceeded 1 m/s. Frame rates are uncapped game
update rates on a virtual display. CPU samples exclude network and disk
waits and use only common cell coordinates within each pair.

| In run order | Original 1 | Optimized 1 | Optimized 2 | Original 2 |
| --- | ---: | ---: | ---: | ---: |
| Distance (m) | 700.28 | 701.26 | 702.40 | 708.91 |
| Game updates per second | 384.05 | 276.09 | 311.88 | 337.81 |
| p95 frame time (ms) | 3.99 | 5.74 | 4.95 | 4.47 |
| p99 frame time (ms) | 5.72 | 7.08 | 6.34 | 5.57 |
| Matched patch CPU including load (ms) | 715.58 | 562.96 | 575.50 | 770.57 |
| Matched patch CPU during motion (ms) | 54.74 | 46.48 | 54.31 | 57.64 |
| Patches during motion | 13 | 13 | 13 | 13 |
| Live responses during motion | 3 | 3 | 3 | 3 |
| Live CIP range reads during motion | 1 | 1 | 1 | 1 |

All four runs read 152 cells, including 134 patch applications and 18 full
cells. Every shared cell matched after decoding. The same 13 patches were
applied during motion on each drive. In each drive the live tile host
returned one full cell and two OSM tag ranges during motion. The other
cell reads occurred around the initial load. The full-session cell payload
was 13,879,821 bytes per run. Those 134 reconstructed cells occupied
48,989,566 bytes before and 51,653,768 bytes after optimization.

Across the two pairs, CPU time in the patch operation fell 23.4% including
loading and 10.3% during motion. Each drive saved about 5.8 ms of patch
CPU over 80 seconds of movement. Whole-game frame rates were lower with
the faster encoder in both pairs, and the p95 and p99 frame times rose.
Time from level request to motion was 86.5, 100.3, 97.5 and 90.9 seconds
in run order. In the second pair the machine averaged 43.1% CPU and 75.8%
GPU utilization with the optimized build and 38.1% CPU and 77.5% GPU with
the original. These are system totals. The comparisons cannot isolate
the cause of the frame-rate difference. Keep this off the live switch
pending a controlled frame-time investigation and a CDN-hosted patch trial.
