# Local CIP storage and grouped decoding

Eleven experiments for servers already using compact cells. All default off. Restart the server after changing its environment.

* `BNGE_CIP_BATCH=1` groups up to four requested map layers per native decode. It also reads LiDAR road heights and the corresponding gaps together.
* `BNGE_CIP_PACKS=1` stores small cells arriving in one range in immutable local packs. Existing loose files remain usable. Reverting to loose-only mode leaves packs on disk and may download their contents again. Use separate cache roots for comparisons.
* `BNGE_CIP_DIRECT=1` reads LiDAR road heights directly and limits duplicate local files during normal driving. See [the driving experiment](#driving-and-direct-reads) below.
* `BNGE_CIP_OUTPUT=1` reduces duplicate writes of generated terrain and textures. It can also run independently when the map source falls back. See [generated output](#generated-output).
* `BNGE_CIP_REUSE=1` reuses staged road files, combines some terrain repaints and skips confirmed duplicate surface deliveries. See [road file reuse](#road-file-reuse).
* `BNGE_CIP_GROUND=1` corrects late photo materials on graded terrain and speeds up reading neighbouring road cells. See [late photo materials and road grading](#late-photo-materials-and-road-grading).
* `BNGE_CIP_DEFER_PHOTO=1` delays the first full detailed photo on cold starts (including aerial imagery). Leave this off for normal tests. It can delay grading.
* `BNGE_CIP_PLANS=1` reads pre-generated road plans from a local file and marks complete plans for export. It also enables late material correction. See [local road plan packs](#local-road-plan-packs).
* `BNGE_CIP_DRIVE=1` avoids keeping a second copy of distant tiles while moving and spaces out retries for missing elevation. Use this for exploring new routes. Leave it off for frequent repeat visits. See [longer drives](#longer-drives).
* `BNGE_CIP_ADAPTIVE=1` enables DRIVE and late photo correction, keeps costly distant tiles and learns which areas you revisit. It also saves ground decisions from the original photo. See [adaptive retention](#adaptive-retention).
* `BNGE_CIP_ELEVATION=1` reads a local regional elevation pack and identifies missing offline inputs. See [regional packs and repeat visits](#regional-packs-and-repeat-visits).

The regular CIP switch, release, code-input checks, weekly data pins, coverage and fallbacks still apply. No new CDN format, kernel export, terrain key or game setting is needed. The switches are excluded from block cache settings because the stored inputs and generation rules are unchanged. A late correction can change the delivered materials. There is no migration or destructive rewrite of an existing cache.

## What changes on a read

BCIP already supports selecting sections from one compressed frame. Repeated one-section requests inflate overlapping prefixes. The reader now shares a decode among co-requested sections. It reserves missing names under the decoded cache lock, releases it for I/O, publishes its own results before waiting on another loader, and counts each retained section once. A damaged batch retries individual sections. Map workers still own priority, tag joins and fallback. Places stay separate because a single decoded section can exceed 90 MB.

The storage unit is an existing z12 parent, up to 16 z14 records. A pack is created only when two or more nonempty cells of at most 32 KiB each arrive for that parent together. Its path is `cells/tiles/12/X/Y.cips1` under the same release and build. The ordinary cache can evict it. A saved area or route intersecting it protects the whole parent. The cache map counts only the children and layers actually stored.

On disk the first 32 bytes are SHA-256 of `cips1/RELEASE/BUILD/` followed by the entire remaining file. That remainder starts with a little-endian u32 unpacked size, then an earthfast tile pack containing original BCIP records. Zero means uncompressed. Otherwise it is a level 1 Zstandard frame, kept only if it saves at least 5%. Both stored and expanded sizes are bounded. The digest detects corruption and misplacement, and does not authenticate the source. Readers retain at most 16 packs (8 MiB of cell payload per reader) and check file identity on access.

The first atomic hard link wins. Single arrivals, late additions, empty markers, larger cells and filesystems without hard links use the original loose path. Writers never append to an existing pack. Damaged packs are misses. A bad inner section bypasses that member for the process and leaves its neighbours intact. Packing is opportunistic, so individual demand reads can give no disk savings.

## Measurements

Linux, dev `2411366b5062` against both switches enabled. Release `2026-12-16.0`, CIP build `201352aeb0de6437`, Mapterhorn `0.0.13`. Each pair uses the same original BCIP records and the ordinary offline reader with a rebuilt local archive. Measurements are medians. The Kansas replay used nine runs and the two additional samples five each. CPU and elapsed times are in milliseconds. The read sweep drops reader caches and requests all map layers except places, plus LiDAR and gaps when present. The OS file cache can be warm.

| Sample | Metric | dev | Both |
| --- | --- | ---: | ---: |
| Kansas, 125 cells | Read CPU / elapsed | 232.8 / 233.3 | 149.5 / 149.5 |
| | Fill CPU / elapsed | 25.6 / 25.6 | 19.5 / 19.5 |
| | Tile files / allocated bytes | 125 / 3,104,768 | 13 / 2,273,280 |
| | Write calls / kernel write bytes | 125 / 3,194,880 | 13 / 2,293,760 |
| Sparse, 1,144 cells | Read CPU / elapsed | 1,594.0 / 1,594.9 | 990.1 / 990.6 |
| | Fill CPU / elapsed | 201.5 / 202.3 | 232.9 / 233.3 |
| | Tile files / allocated bytes | 1,144 / 5,820,416 | 354 / 4,456,448 |
| | Write calls / kernel write bytes | 1,146 / 8,011,776 | 356 / 4,476,928 |
| Five dense city cells | Read CPU / elapsed | 180.7 / 180.7 | 124.4 / 124.4 |
| | Tile files / allocated bytes | 5 / 6,684,672 | 5 / 6,684,672 |

The sparse sample uses part zero of shards 151, 855, 1366, 2030, 2505, 2612 and 3644. The city tile IDs are 138139660, 138129006, 317672313, 293554675 and 147673796. Verification outside timing compared all 24,061 sections with full native decodes, including places, array keys, order, dtypes, shapes and raw bytes. The two empty Kansas markers were also checked.

File totals count tile payloads and their filesystem allocation. Linux process I/O counters include archive directory work during prefetch. They measure writes charged by the kernel and cannot predict physical SSD wear. In both modes every read sweep and repeat prefetch reported zero write calls. Sparse repeat prefetch CPU rose from 40.3 to 45.9 ms. Batching drove the read benefit. A separate seven-run Kansas sweep measured 137 ms with batching alone and 144 ms with both enabled.

## WorldLab

The offline fixture came from a Kansas capture at 38.85, -98.2. The cache copies retained the same source data and omitted plans, blocks, revisit, roadz, vegetation, roadwidth, mapdata-mirror, seacarve and index.tsv. Each run used `--small --steady --offline --rebuild`, an 8 km view, the release and build above and a fresh server. The control used the original server directory. These are single pairs with different scheduling, so they show end-to-end variability.

* With all 125 tile records already cached by area prefetch, dev settled in 64.8 s and the experiment in 62.5 s. WorldLab reported 46.64 vs 42.12 CPU seconds. Graded ground appeared at 6.14 vs 4.88 s. These captures predate grouping concurrent cold misses.
* The first cold run used a local archive built from the same original bytes, with no cached CIP directory. It exposed a limitation of range-only packing. The server asked for individual cells, producing 123 loose files in both runs. The control took 62.9 s and the experiment 64.3 s.
* With packs enabled, a cold demand can now wait up to 4 ms for other callers of the same priority and parent. Four distinct requests release the group early. Hits, late arrivals to an existing pack and explicit prefetch skip this delay. No additional cells are requested. A failed group allows a single-cell retry.
* In the final cold pair the control settled in 64.0 s (46.87 CPU seconds) and the candidate in 65.7 s (47.69 CPU seconds). Graded ground arrived at 5.11 vs 6.43 s. All 123 requested records matched exactly. The control created 123 tile files, the candidate 104 loose files and 9 packs. Allocation fell from 3,104,768 to 3,047,424 bytes, a 56 KiB saving. The 4 ms grouping window can add latency on a first visit. Keep this mode experimental. The large prefetch savings did not carry over to a normal cold load.

In both the prefilled and final cold comparisons, the three cameras at 60 seconds in look and kind modes matched in every RGB pixel (3,110,400 pixels per pair). WorldLab found zero changed terrain samples, object meshes, vegetation tiles or road surfaces. Both sides reported 16 existing terrain-edge steps above 0.75 m and offline weather failure. The renderer omits some objects including turbines. No in-game test was run.

## Reproducing the measurements

Use a fresh cache directory for the initial WorldLab capture. Use the build and Mapterhorn release actually recorded there. The benchmark replays a single full-area prefetch, checks original bytes and every decoded section, then measures a read sweep and a repeat prefetch. It creates a temporary local archive from the loose inputs. Its directory layout and range boundaries can differ from the CDN. It excludes network, game and GPU time.

```sh
.venv/bin/python tools/worldlab capture 38.85 -98.2 --small --steady --rebuild \
  --cache build/cip-source --out build/cip-capture --env BNE_V2_CIP=on
cells=build/cip-source/mapdata/raw/cip/2026-12-16.0/201352aeb0de6437/cells
.venv/bin/python tools/benchmark_cip_store.py "$cells" --mt-release 0.0.13 --runs 9 \
  --server-dir ../untouched-dev/server
BNGE_CIP_BATCH=1 BNGE_CIP_PACKS=1 .venv/bin/python tools/benchmark_cip_store.py "$cells" \
  --mt-release 0.0.13 --runs 9
```

For the prefilled comparison, omit the original `cells/tiles` directory from each private cache copy and pass `--seed PATH/TO/COPY/.../cells` on its benchmark run. This creates a new tiles directory and refuses to overwrite one. Run WorldLab offline on both caches. Set `BNE_V2_CIP=on`, `BNE_V2_CIP_BUILD` and `BNGE_OVERTURE_RELEASE` with `--env`, plus both experimental switches on the candidate only. For cold tests add `--archive build/cip-fixture` to one benchmark run, omit the entire CIP subtree from both cache copies and set `BNE_V2_CIP_URL` to the absolute path of `build/cip-fixture` on both sides. The export preserves the original layer metadata and copies the airport snapshot if present. Keep this partial archive private and offline. Compare at equal timestamps to avoid changes in the on-image clock.

```sh
.venv/bin/python tools/worldlab compare build/control build/candidate
for capture in build/control build/candidate; do
  .venv/bin/python tools/worldlab render "$capture" --at-time 60 --size 960x540 \
    --camera orbit:400,200,35 --camera chase --camera top:750 --mode look,kind
  .venv/bin/python tools/worldlab check "$capture"
done
```

The batch and pack experiments change the local representation of compact map inputs only. They do not replace the map data mirror, elevation rasters, imagery, generated terrain, or the derived road-height files. The raw road LiDAR sections are lossless. The other caches, network transfer size and CDN storage are unchanged by design. Test interactive drives on Windows and storage devices with different allocation sizes before enabling this by default.

## Driving and direct reads

Enable `BNGE_CIP_DIRECT=1` on a CIP server. The comparison below also used `BNGE_CIP_BATCH=1` and `BNGE_CIP_PACKS=1` on both versions. Unset the direct switch and restart to go back. The mode prevents new copies. It leaves old files for normal eviction.

* RoadZ takes heights and gap data from the CIP reader in memory. Existing standalone files still take precedence. Both paths share the Lines constructor, source identity checks and fallback. Local availability probes check that the record is still on disk. Workers still keep their small shared gap decisions.
* MapData skips new uncompressed canopy and landcover mirrors. A saved area or retry with a local CIP record skips the duplicate layer file. If the record was evicted and only decoded arrays remain, the save still writes the layer. CIP roads with at most 32 source IDs skip the extra decoded disk copy. Larger joins can still use it.
* A complete anchor tile eligible for bulk restore keeps its finished shape with its location in the cache map. When that save succeeds, the worker skips the intermediate mesh NPZ. Failed saves and individual requests that missed bulk restore despite an existing finished shape keep the usual fallback. Global tiles are unchanged.
* Single demand misses skip the 4 ms grouping wait. Explicit multi-cell prefetch still packs cells. This traded 10 additional CIP tile files and 76 KiB of allocation for removing the wait on this route.

### WorldLab driving comparison

The control was `0ca51a7e4429`. The same Linux machine, offline data pins above, 8 km view and small memory profile ran both. The local archive contained 136 original cells. Each copy started without the CIP subtree or the derived files listed above. Other sources were primed. Normal revisit writes were enabled. WorldLab waited for the initial scene, drove north for 52 seconds at 24 m/s (about 1.25 km), then waited for the last tiles. Pose ticks put the endpoints about 5 m apart.

| Measure | Prior branch | Direct |
| --- | ---: | ---: |
| Startup write bytes (decimal MB) | 290.89 | 165.49 |
| Motion write bytes (MB) | 310.49 | 261.09 |
| Motion write calls | 10,214 | 9,765 |
| Full replay write bytes (MB) | 602.01 | 428.62 |
| Full replay cancelled bytes (MB) | 20.61 | 20.74 |
| Motion / full server CPU seconds | 38.79 / 85.38 | 38.17 / 84.05 |
| Peak sampled PSS (MiB) | 2,307.8 | 2,372.3 |
| Seconds before motion, including quiet time | 66.05 | 65.60 |
| Standalone road height and gap files | 46 | 0 |
| Map mirror files / payload bytes | 415 / 84,925,941 | 13 / 84,348 |
| Revisit files | 1,059 | 601 |

One full drive per version. File counts are new or changed paths remaining at the end. Both kept 10 gap decisions. Linux counters cover all server processes, logs and temporary game files. The nearest samples span 52.71 and 51.89 seconds of motion respectively. The rate fell from 5.89 to 5.03 MB/s. Cancelled bytes are reported separately. These counters cannot tell how many writes reach flash.

Two additional cold starts per version used the same empty-cache setup with `--stop-after 30` and no motion. The first pair ran direct first and the second control first. Across all three cold launches per version, median time to graded ground was 5.67 s for the control and 5.76 s for direct. Median distant terrain completion was 23.69 and 24.02 s. At the sample nearest 29 seconds median write volume was 289.11 and 165.67 MB. Startup writes fell consistently. There is no clear cold latency win in this sample.

On a stationary warm restart at the same origin, both restored 252 of 252 distant tiles. The control and direct runs settled in 53.2 and 53.3 s, used 16.02 and 15.36 CPU seconds and wrote 83.49 and 83.02 MB. WorldLab includes 20 seconds of quiet after the last file message. Late horizon objects contribute to the wait.

WorldLab found zero changed terrain samples, meshes or vegetation tiles and no change in floor, drawn road or headroom on both the drive and the warm revisit. Ten pairs of 960×540 frames matched in every RGB pixel. Both driving runs flagged 11 terrain-edge height steps over 0.75 m and unavailable offline weather. The renderer omits wind turbines and no AI lanes qualified for the automated vehicle check. These results cover one rural route. Windows, live CDN latency, dense LiDAR areas and in-game driving still need testing.

### Repeating the drive

Use the offline setup above with the source capture also covering the drive. Keep separate caches. Omit `--rebuild` so revisit writes are active. Add `--drive 52 --heading 0 --speed 24` to both captures, and `--env BNGE_CIP_DIRECT=1` only on the candidate. For a warm revisit, reuse the respective cache in a fresh server at the same starting point without the drive options.

```sh
.venv/bin/python tools/worldlab compare build/control build/candidate --drive
for capture in build/control build/candidate; do
  .venv/bin/python tools/worldlab report "$capture"
  .venv/bin/python tools/worldlab check "$capture"
  .venv/bin/python tools/worldlab render "$capture" --at-time 55 --size 960x540 \
    --camera orbit:400,200,35 --camera chase --camera top:750 --mode look,kind
  .venv/bin/python tools/worldlab render "$capture" --at-time 132 --size 960x540 \
    --camera orbit:400,200,35@38.861,-98.2 --camera top:750@38.861,-98.2 --mode look,kind
done
```

## Generated output

Set `BNGE_CIP_OUTPUT=1` before starting the server. Leave it unset for the default behavior. No cache purge or CDN change is needed. The layout of the files BeamNG opens is unchanged.

* For eligible photo jobs the worker returns the height grid and material indices with the block. The server applies the normal photo corrections in memory before publishing the terrain once. This can avoid a second full `.ter` write. The extra transfer is bounded at 1,024² samples (about 3 MiB per eligible block). Blocks without lawn or snow and oversized blocks keep the original writer. A stand-in, rim skirt or early ground reader can still require immediate publication. Later photo or snow updates may still rewrite it.
* Identical empty layer PNGs from one block can share a file via hard links in the game's staging area. Repainting replaces just the affected path. Unavailable links or non-private staging fall back to ordinary writes. The game still sees all the expected filenames.
* The revisit record can store a 1,024 or 2,048 px BC7 base texture as `base.bc7x16`. The 148-byte header is followed by 16 lanes, one per byte position within each BC7 block, for the existing Zstandard pass. Restoring the record reverses that permutation, including every mip. This trades CPU for fewer bytes and fewer loose DDS files. The live game DDS and photo remain private copies with their normal timestamp order. This server can read either representation with the switch off. An older server can regenerate an unrecognized entry.
* The worker runway database snapshot uses level 1 Zstandard when its uncompressed size is 64 KiB to 64 MiB and compression saves at least 5%. Workers verify the stored bytes before unpacking. The first stand-in photo can encode on its existing background thread instead of waiting for the provisional terrain worker. GPU selection is unchanged.

### Controlled output measurements

Linux, five alternating pairs with identical inputs. MB is decimal. The terrain case is synthetic, 1,024² samples with a photo that changes half of the lawn. The textures are the first eight 2,048 px base DDS files by path from the Kansas control drive. The texture benchmark covers the cached copy only. It uses the actual revisit writer and reader. Values are medians.

| Operation | Kernel writes, MB before → after | CPU ms before → after | Wall ms before → after |
| --- | ---: | ---: | ---: |
| Publish corrected terrain and masks | 6.50 → 3.21 | 35.5 → 29.7 | 50.9 → 49.1 |
| Cache eight textures | 44.77 → 30.33 | 12.2 → 165.6 | 12.2 → 194.3 |
| Read and byte-check all eight | 0 → 0 | 10.8 → 120.0 | 11.2 → 137.9 |

All terrain, mask and restored texture bytes matched. The same 21 game paths occupied 7 unique files with hard links, down from 21. The revisit directory needed 2 files instead of 10. The temporary airport snapshot from the first city pair shrank from 7,650,112 to 3,371,169 bytes and unpacked byte-for-byte. This saves about 4.28 MB per launch. No cache deletion is included in the savings.

The cost of texture compression is real, about 19 ms extra CPU per 2,048 px texture on save and 14 ms on read in this test. The OS page cache was warm. Machines with fast storage and limited CPU may benefit from leaving the switch off. The game can still create its own files.

### WorldLab output comparisons

The control used `5d97c2f` with batch, packs and direct reads enabled. The candidate also enabled compact output. Linux offline captures used the same primed sources for each pair, fresh generated files and cold local CIP storage, with the release and build above. WorldLab samples the server process tree about once per second, including logs, temporary files and writes that the kernel later cancels. The gross write totals cannot predict physical SSD wear. Neither network latency nor BeamNG frame time was measured.

Lower Manhattan started at 40.7111, -74.0044, near the Brooklyn Bridge. The archive contained 217 original cells and 4,557 sections. The centre used Mapterhorn zoom 16 (512 px tiles, about 0.91 m sample spacing at this latitude). The source included USGS 3DEP-derived road heights, with 15 lines and 505 finite elevations out of 506 stations in cell `14/4823/6160`. The replays read prepared LiDAR data, without reprocessing point clouds. Spacing alone says nothing about vertical accuracy.

| Pair | First terrain s | Graded s | Far s | Elapsed s | CPU s | Written MB | Cancelled MB | Motion MB | Motion CPU s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Kansas 1 | 3.28 → 3.80 | 7.42 → 9.73 | 27.24 → 35.41 | 142.10 → 150.30 | 99.05 → 113.51 | 429.14 → 333.43 | 28.03 → 14.21 | 259.94 → 175.23 | 44.72 → 52.81 |
| Kansas 2 | 2.31 → 3.85 | 5.55 → 8.47 | 25.52 → 30.82 | 139.80 → 144.60 | 101.28 → 94.65 | 367.59 → 392.32 | 20.29 → 14.14 | 200.12 → 232.71 | 50.10 → 40.86 |
| Manhattan 1 | 24.87 → 14.68 | 120.74 → 93.03 | 195.18 → 191.68 | 844.90 → 834.70 | 1401.81 → 1386.07 | 1288.82 → 1274.86 | 348.07 → 338.44 | — | — |
| Manhattan 2 | 17.42 → 17.92 | 113.50 → 97.02 | 193.48 → 152.56 | 213.50 → 214.00 | 369.15 → 382.65 | 793.14 → 836.62 | 45.19 → 51.04 | 88.01 → 95.79 | 67.41 → 67.25 |

Each cell reads previous → compact. Motion columns use the samples nearest the drive boundaries. Timing and process CPU reflect different amounts of completed work. All runs shared a cloud host with a four-CPU quota. Other captures, rendering or tests could be active. The first pairs used the same byte permutation with a slower array copy. The second pairs and controlled measurements used the final contiguous copy.

* Kansas used the 8 km route above. Both drives lasted 52 seconds at 24 m/s. The first pair ran control first, the repeat ran compact first. In the first pair WorldLab received seven terrain files in the control and five in the candidate as streaming selected different block centres. All 28 common heightmap, terrain, mask and photo payloads matched. In the repeat the counts reversed to six and seven, with 41 identical common payloads. Three and five photo inputs respectively could be matched across versions by hash. Their restored DDS files were identical. Both Kansas comparisons reported unchanged floor, drawn road and headroom in the shared footprint (900,305 m²). Terrain-edge steps over 0.75 m were 11 vs 18 in the first pair and 18 vs 11 in the second. The start frames matched, while the end frames differed. More blocks streamed in the version with higher motion writes in each pair. Neither the saving in the first nor the increase in the second isolates the effect of this switch.
* Manhattan used a 3 km view, 6 GB setting, steady conditions and 2,048 px photos. A preliminary online 8 km source capture timed out before the scene went quiet. The first offline pair omitted the raw NOAA bathymetry tiles when clearing generated seabed data. The test harness restored the same 37 source files at about 480 seconds in each run. Both timed out before driving with 23 of 37 roads ready. These are diagnostic runs. All 27 common terrain-related payloads matched and WorldLab found no changed terrain samples. Each had 19 edge steps and the same warnings about six low and three high road surfaces. Some distant buildings and signs differed.
* The second city pair had all 37 depth tiles at startup. Both drove for 36 seconds at 14 m/s on a heading of 28° beginning at 145 s. This tests streaming during a cold load. Neither reached a fully loaded city. All four city runs prefetched 16 LiDAR cells with zero failures. Some surrounding DEM and map data was unavailable offline. In particular road planning ahead of the car hit a missing zoom 15 DEM tile. WorldLab checks also flagged road and terrain-edge issues. This test cannot establish full city coverage.

The first city preview photo in the second pair took 16.92 → 1.02 seconds. Its queue wait fell, but the player still needed the provisional block. Around 13 seconds went to provisional road work alone in each version. The time to first terrain was effectively flat in that pair. Graded terrain arrived earlier in the compact city runs. Kansas showed the opposite in the full drives. Keep this experimental until repeated live runs on Windows show both an I/O benefit and acceptable CPU cost.

Three additional Kansas starts per version used `--stop-after 16`, no driving and alternating order. Median first terrain rose from 3.04 to 3.30 s and graded ground from 8.51 to 9.31 s. Median server CPU fell from 29.86 to 27.34 s and gross writes from 87.28 to 60.28 MB. A 16-second window can include less work when loading slows. These results do not establish a general cold-start improvement.

**Visual checks.** For each pair, two 960×540 cameras in appearance, height and normal modes isolated the terrain and ground tiles at 60 s in Kansas and 397 or 142 s in Manhattan. All 24 pairs matched pixel for pixel. Full scenes differed with streamed objects, terrain coverage and timing. At the end of the second city captures, 7/37 vs 10/38 road tiles were ready. Both logged two planning failures on missing DEM tile `15/9648/12316` and 32 edge steps. WorldLab excluded 125,030 m² with missing road tiles from the road comparison. The higher write total includes more completed tiles. The candidate used fewer write calls during motion (4,539 → 2,633), yet wrote more bytes.

On the next Manhattan block at 210 s, all 1,048,576 height samples and the hole pattern matched. The published base JPEGs differed at 33,973 of 4,194,304 decoded pixels. The material maps differed at 368 samples (342 lawn/dirt changes and 26 to asphalt). A late gas station pad rebuild was logged on the control. Timing, available inputs and the output change are confounded, so this comparison does not establish a cause. With `--only terrain --camera top:550@40.71570,-74.00592` the two 960×540 appearance frames differed at 58 pixels with a maximum channel change of 3/255. Height and normal frames were identical. The 320 m half-width crop was identical in all three modes.

### Repeating the output tests

Use a private source capture and archive per location as above. The control is `5d97c2f`. Remove generated products from **copies** of the source, including the local CIP directory as in the cold tests. Preserve raw `seacarve/bathy/*.tif` files for coastal cities. Use a fresh cache per launch. Keep revisit writes enabled by omitting `--rebuild`. Example for a city pass from the candidate checkout, using the control server in a second checkout and a matching local archive and release:

```sh
.venv/bin/python tools/worldlab capture 40.7111 -74.0044 --out build/ny-control \
  --cache build/ny-cache-control --server-dir ../control/server --offline --steady \
  --quick --setting maxRamGb=6 --setting viewDistanceKm=3 --extra=--pin=off \
  --drive-at 145 --drive 36 --heading 28 --speed 14 --timeout 196 \
  --env BNE_V2_CIP=on --env BNE_V2_CIP_BUILD=201352aeb0de6437 \
  --env BNGE_OVERTURE_RELEASE=2026-12-16.0 --env BNE_V2_CIP_URL="$PWD/build/ny-archive" \
  --env BNGE_CIP_BATCH=1 --env BNGE_CIP_PACKS=1 --env BNGE_CIP_DIRECT=1
```

For the second pass change both directories, drop `--server-dir` and add `--env BNGE_CIP_OUTPUT=1`. Use WorldLab `compare`, `report`, `check` and `render` as for the Kansas drive. Match the camera coordinates, timestamp and resolution. Check both the served file hashes and the final rendered scene. To measure only output writes, use a Kansas control drive cache with ordinary loose base textures and the same Python environment as the server.

```sh
.venv/bin/python tools/benchmark_cip_output.py build/ks-cache-control --runs 5
```

The benchmark alternates order, writes only in temporary directories and verifies all restored DDS bytes and every generated terrain and mask file. It times texture restoration and verification separately. Interprocess transfers, device flushes and GPU time are outside the timed region.

To isolate the terrain and surrounding tiles from objects that arrive at different times, use the same timestamp for both versions. For the second city pair:

```sh
.venv/bin/python tools/worldlab render build/ny-control --at-time 142 --size 960x540 \
  --only terrain,ground --camera top:400 --camera orbit:400,200,35 --mode look,height,normal
```

## Road file reuse

`BNGE_CIP_REUSE=1` targets three sources of repeat work. It can run independently. Restart the server with the variable unset to restore the previous behaviour.

* The worker already reads newly built road files for packaging and game delivery. It compares an existing destination by size and full bytes, leaving an identical file alone, including on a revisit hit. Otherwise it moves the private single-link file into place with the staging replacement operation where possible. Shared models and textures stay in place. A cross-volume or sharing error falls back to the ordinary atomic writer. New generated sets publish the manifest last. Names, bytes and existing game slot lifetimes are preserved.
* A fresh road repaint can also service an outstanding pad update for the same block. The server keeps new updates that arrive during the job and restores pending work on failure. Jobs already in flight and late switches stay separate.
* When a road surface is provisional and has a content hash, the server can send an opaque `skinReceipt` with it. The mod returns `skinReceipts` on a pose after the parts have been made. Pending, parked and failed parts cannot confirm installation. Only the latest request for that tile and anchor counts. A matching confirmation allows the server to skip identical recovery deliveries while it continues to retry missing inputs. New content, drops, reskins, anchor changes and swaps invalidate the confirmation. Older clients and missed confirmations retain the normal recovery policy. WorldLab simulates success when it captures the referenced files. This tests the protocol separately from Lua object creation.

### Fixed road files

`tools/benchmark_cip_roads.py` replays recorded road content and surface files through private staging and publication on the same filesystem. Each of five trials per version alternates which version runs first. It checks each source hash and compares every output byte. Values sum the separate content and surface medians, previous → reuse. MB are decimal Linux process write bytes.

| Input | Files | MB | Write calls | CPU ms | Wall ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Manhattan control below | 321 | 91.10 → 45.55 | 642 → 321 | 118.23 → 56.95 | 123.84 → 58.13 |
| Earlier long Manhattan capture | 459 | 127.89 → 63.94 | 918 → 459 | 156.66 → 72.14 | 175.58 → 80.54 |
| Kansas control below | 213 | 9.25 → 4.62 | 426 → 213 | 37.38 → 27.39 | 38.31 → 27.78 |

All outputs matched. These figures cover the private write and publication only. They exclude generation, cache storage, game slot aliases, verification and device flushes. The final installed file sizes are unchanged. A repeated build still writes its private inputs.

### WorldLab drives with reuse

Control `6dfa0cb` and candidate both used batch, packs, direct and output. Each started with a clean generated cache and local CIP store, the same offline archive and raw sources, including the 37 coastal depth tiles. The OS file cache could be warm. Both ran on a shared four-CPU Linux host with other tests and rendering active for part of the experiment. Each route ran once per version, control first. Time to first terrain uses `anchor_ready`. Motion measurements use the samples closest to each drive boundary. Gross write bytes include temporary files, even if later cancelled. They do not measure physical SSD wear.

| Route | First terrain s | Graded s | Far s | CPU s | Gross MB | Cancelled MB | Motion MB | Motion CPU s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lower Manhattan | 9.53 → 11.83 | 41.52 → 59.86 | 80.91 → 94.51 | 765.82 → 779.80 | 1155.83 → 975.79 | 208.66 → 115.17 | 125.37 → 121.05 | 88.59 → 105.38 |
| Kansas | 2.21 → 2.45 | 5.37 → 4.95 | 21.14 → 19.60 | 87.78 → 85.60 | 329.64 → 355.65 | 19.45 → 13.91 | 173.35 → 202.07 | 34.44 → 32.88 |

**Lower Manhattan.** Near the Brooklyn Bridge, both prefetched 16 of 16 LiDAR cells and used zoom 16 terrain. WorldLab saw 46 → 17 surface messages and 184 → 68 slot assignments. Both delivered 17 distinct surface keys. Consecutive identical deliveries for a key fell from 29 to zero with 17 simulated confirmations. All 15 common final surfaces matched by normalized placement and shape hashes. Each side had two other keys. WorldLab found no change in the comparable floor, road or headroom, excluding 78,301 m² for missing tiles. Neither capture settled. At the cutoff 14/39 → 15/39 roads were ready. Both hit missing DEM tile `15/9648/12316` during road planning (2 → 4 errors), 32 terrain edge steps above 0.75 m, and warnings for low and high roads. Both had three terrain refreshes, including two separate late pad updates. These captures show no reduction in repaint count.

At 225 s, six terrain and ground renders matched pixel for pixel. With roads, decks and sidewalks included, 1,120–1,459 pixels out of 518,400 differed by view and mode. Full scenes also differed as objects streamed in. The two shared final blocks matched in all 2,097,152 heights and final base JPEGs. **The material grids did not match.** On the start and next shared blocks respectively, 424,668 and 446,376 samples changed from dirt to lawn, affecting potential grass placement and grip. The candidate sent both revisions with a stand-in photo. The final photos arrived 0.11 and 2.75 seconds later. The previous start-block revision, sent with full photos on both sides, had identical materials. On the provisional start block it was the control that used a stand-in and had more lawn. Applying the same photo classifier to copies of both final grids with the decoded JPEGs reduced the differences to 7,963 and 9,301 samples. The JPEG differs from the original RGB input. This implicates photo timing but does not establish a cause. The game may already use a committed terrain file, so rewriting it in place to catch up is unsafe.

**Kansas.** Both settled and ended with 37/37 roads ready. There were no repeat surface deliveries to eliminate. All 73 surface keys, 28 shared terrain-related payloads, and six pre-drive views of roads and ground matched. WorldLab found no floor, road or headroom change over 900,305 m² in common. Edge warnings went from 18 to 11. The runs streamed different terrain centres, with three → four new blocks delivered after the start. End views differed. This explains why the fixed-file saving cannot be applied to an entire drive.

**Cold starts.** Three additional 12-second stationary Kansas starts per version alternated order by pair, starting with reuse. Median first terrain was 1.857 → 2.122 s and graded terrain 3.48 → 4.27 s. Median sampled CPU was 35.09 → 34.42 s and gross writes 122.88 → 106.56 MB. A fixed window can include different amounts of work. The full drives and short starts do not establish a general improvement in cold loading.

### Repeating the reuse tests

Use the [output test](#repeating-the-output-tests) recipe with the control server at `6dfa0cb`, adding `--env BNGE_CIP_OUTPUT=1` on both sides. Use independent copies of the raw inputs. For the candidate, remove `--server-dir` and add `--env BNGE_CIP_REUSE=1`. The updated WorldLab client works with both.

* In Manhattan replace the movement and timeout arguments with `--drive-at 235 --drive 32 --heading 28 --speed 14 --timeout 285`. Render at 225 s and 285 s.
* In Kansas use the Kansas archive and coordinates above with `--small` in place of the quick view and custom city settings. Use `--drive 52 --heading 0 --speed 24 --timeout 820` and render at 60 s and at the end. For short starts replace the drive arguments with `--stop-after 12`.
* Compare both captures with WorldLab. To check visible layers at a fixed time, use `--camera top:450 --camera orbit:400,200,35 --size 960x540 --mode look,height,normal` with `--only terrain,ground,road,sidewalk,deck` and again with `--only terrain,ground`. Compare the material names in the matching .ter blocks separately. A matching photograph cannot establish surface equivalence.

```sh
.venv/bin/python tools/benchmark_cip_roads.py build/ny-control --runs 5
```

The targeted regression suite passed with all switches off and again with all five enabled (538 passed and two Fells Point cache-dependent tests skipped per configuration). The two Lua road suites passed 634 checks under LuaJIT. Keep the switch experimental pending tests of in-game installation, grip, cold load and Windows disk behaviour.

## Late photo materials and road grading

A detailed photo can arrive after the game starts using a block. The previous server could display the new texture while leaving the old lawn and dirt classification in the terrain. With `BNGE_CIP_GROUND=1` or `BNGE_CIP_PLANS=1`, a graded block that outlasts the photo wait can receive a second terrain message. The correction runs on a worker using the same RGB and classifier as the normal delivery. It writes a private .ter and only masks whose materials changed, reusing the height PNG and other masks. An unchanged grid costs no output writes. The old files stay available through the existing terrain tickets. A failed or superseded job cannot replace the active block.

This also covers the final refresh after a skipped or partial photo, including a revisit hit. A second pass needs the original lawn and snow candidates. Otherwise a partial photo can permanently turn a lawn into dirt. The block retains a bit per sample for each candidate class present, plus the original compressed masks for affected layers, in memory. A later correction can restore material without turning native dirt into lawn or changing samples hidden under holes. The extra refresh path excludes provisional and winter updates. An additional terrain refresh may cause an in-game hitch. Check vegetation, grip, release of files and frame time on a Windows client before enabling this by default.

For grade separation, eight clean resident CIP road layers need one check of the current join versions. The reader preserves caller order and updates the memory cache's eviction order. It routes misses, incomplete data, LiDAR fallback, old joins and instrumented reads through the normal batch loader. In six alternating pairs of 1,000 lookups of eight resident empty road layers, median CPU time fell from 343 to 23 ms, with zero writes in either mode. This measures lookup overhead only. Geometry, downloads and solving the road grades are excluded.

The independent `BNGE_CIP_DEFER_PHOTO` switch lets the provisional height worker finish returning its road joins before the full generated photo starts. The preview still runs alongside it. Warm photos and fast starts retain their original scheduling. A trial using fewer crossing checks changed 7,568 provisional height samples in Manhattan. That shortcut was discarded.

### WorldLab ground tests

Repeat the [reuse tests](#repeating-the-reuse-tests) with control server `527149d`, adding `--env BNGE_CIP_REUSE=1` on both sides. On the candidate add `--env BNGE_CIP_GROUND=1 --env BNGE_CIP_DEFER_PHOTO=1`. The two behaviours were tested together before separating the scheduling switch. The original captures list only the ground flag. For the separate start test, omit the deferral flag and replace the drive arguments with `--stop-after 78`.

Both full drives started with fresh generated and CIP caches, local raw archives and a warm OS cache. Manhattan used the 217-cell archive, USGS 3DEP road data and z16 Mapterhorn terrain at about 0.91 m spacing. Both servers read all 16 initial LiDAR cells. Each row below compares the previous branch with both changes enabled. MB are decimal. Gross Linux process-tree writes include temporary files and logs. Cancellation is reported separately.

| Measurement | Manhattan previous | Manhattan both | Kansas previous | Kansas both |
| --- | ---: | ---: | ---: | ---: |
| First terrain (s) | 12.50 | 11.70 | 1.72 | 2.37 |
| First graded terrain (s) | 57.99 | 63.48 | 4.22 | 8.41 |
| First road tile (s) | 89.62 | 79.00 | 4.60 | 6.04 |
| Distant terrain ready (s) | 99.32 | 100.49 | 21.49 | 29.46 |
| Elapsed (s) | 297.5 | 296.8 | 135.5 | 143.2 |
| Server CPU (s) | 755.32 | 749.38 | 105.09 | 97.55 |
| Motion CPU (s) | 93.95 | 88.47 | 47.76 | 31.50 |
| Gross writes (MB) | 1004.63 | 946.40 | 404.39 | 330.61 |
| Cancelled writes (MB) | 93.75 | 104.62 | 1.81 | 17.22 |
| Motion writes (MB) | 108.34 | 99.20 | 232.79 | 173.75 |
| Motion write calls | 2253 | 2733 | 9097 | 7479 |

In Manhattan the first full photo slipped from 21.26 to 27.08 s. A second short start confirmed earlier initial terrain (11.62 to 11.07 s) with all 1,048,576 heights equal. Deferral trades some later latency for that preview. These single drives overlapped tests and rendering on a four-core host. File counts, write calls and SSD wear are different measurements. A reduction in bytes here does not establish a reduction in physical writes.

* Both Manhattan sessions ended early, with 13 and 14 of 39 road tiles ready. Both lacked offline DEM tile 15/9648/12316 for planning and reported 32 edge steps, one low road and one or two high roads. All 14 shared road surface geometries and six terrain-only renders matched. Full scenes differed where assets arrived at different times.
* The candidate corrected 424,668 samples on the starting block 59 ms after the full photo arrived. The control received the second block's photo late and kept 446,376 lawn samples that the candidate classified as dirt. Both candidate .ter files, height PNGs and full photos matched the earlier on-time control from the reuse test. One reused loose-soil mask differed at 120 pixels, all beneath terrain holes. No other delivered masks differed for those two blocks.
* Kansas settled on both sides with 37 road tiles each, 297 versus 279 distant tiles, and 11 versus 18 flagged edge steps. All 73 shared road surfaces and three shared final material grids matched. Different block coverage affects CPU and bytes. The offline runs measure neither CDN latency nor game frame time.

### Replaying a late photo

Run the following on a WorldLab capture containing a graded block delivered with a placeholder followed by its full JPEG.

```sh
.venv/bin/python tools/benchmark_cip_ground.py build/ny-control --runs 5
```

The replay checks captured file hashes, compares both paths using the same decoded RGB, verifies that the original terrain is intact, compares changed mask files and reapplies the photo to check that it produces no second correction. In five repetitions per case the three distinct Manhattan locations took 58–84 ms of median CPU per correction and wrote 3.26–3.29 MB each. Kansas took 23 ms and 3.17 MB. Terrain and the two rewritten masks matched the before-delivery classifier byte for byte. JPEG decoding can shift sample counts relative to the live renderer's uncompressed RGB.

### Startup and regression checks

The first Manhattan grading stage took 36.03 s on the previous branch and 43.04 s with both experiments enabled. Of the four surrounding road plans in the block worker the slowest took 35.97 and 42.18 s respectively. Those plans run concurrently. The lookup benchmark omits almost all of that work. In particular the old path records a wait for its neighbouring cell pool and the new path records layer waits directly. Compare whole plan times across these versions.

The 30 targeted modules passed with defaults and again with ground corrections and the five earlier options enabled (954 passed, 14 skipped per configuration). Eight modules also passed with photo deferral enabled (164 passed, two skipped). Skips cover disabled dirt features and comparisons requiring an unavailable older commit. The default suite includes reruns after restoring the tracked mod fixtures and terrain material tables in a sparse checkout.

In the separate 78 s Manhattan starts without deferral the control sent terrain at 13.38 s and graded terrain at 67.75 s. The candidate sent terrain at 16.26 s and missed the grading cutoff while the test suite was running. Repeating the candidate with `--stop-after 100` after the suite finished gave 14.99 s for terrain, 28.77 s for the full photo and 63.38 s for graded terrain. The initial and first graded .ter hashes matched the control. These results do not establish a repeatable cold-load improvement. Leave both options off by default.

## Local road plan packs

Use `BNGE_CIP_PLANS=1` for a route that will be visited on a fresh cache. The normal revisit cache already saves complete plans on the computer that generated them. On that same cache the pack can be redundant. A separate generation machine or a disposable generation cache makes the disk saving easier to realise. There is no new download, CDN deployment or automatic export.

### Preparing a pack

1. Start the server or WorldLab with CIP enabled and `BNGE_CIP_PLANS=1`. Choose a dedicated cache for generation. Drive the desired area and stop the capture. A run also needs its original map and elevation sources. Incomplete cells stay eligible for a later retry.
2. Choose the finished run directory under the generation cache's `plans/`. Use the repository's Python environment and the native module for this branch. For example, with a generation run named `example` and a separate destination cache, run the command below.
3. Start the destination server with the same inputs and switches, including `BNGE_CIP_PLANS=1`. A first successful read per plan cache logs `CIP plan hit`. Remove the setting to disable reads and export markers. Other files are unchanged.

```sh
.venv/bin/python tools/build_cip_plans.py build/generation/plans/example --cache build/destination --level 5
```

The exporter atomically replaces `bake/cip-plans.cipp` in the destination. Pass additional finished runs with repeated `--include-run` options. Matching identities and identical records are stored once. Conflicting records abort the export. Use separate output paths when preparing separate regions. The optional `--ranges` report lists the cell and absolute byte offset and length for each plan identity. The range includes its 32-byte digest. The report also binds the full file by SHA-256. A distribution service could serve bytes `offset` through `offset + length - 1` from the corresponding immutable object. The current reader uses local files only.

```sh
.venv/bin/python tools/build_cip_plans.py build/generation/plans/example \
  --include-run build/second/plans/example --cache build/destination --ranges > build/ranges.json
```

In a combined test using Kansas twice and Manhattan once, 20 unique plans survived, 12 duplicates were removed and five incomplete plans were skipped. The 5,615,095 bytes of unique NPZ files became 2,677,056 bytes including a 1,766-byte directory in 0.36 s at level 5. We read each range separately, verified its digest and restored its plan. Reversing the input order without the duplicate yielded an identical file. This measures packing after generation. It excludes source acquisition, planning and imagery. Regional packs need to stay within the reader's index limit.

Use only your own trusted local data. The digest detects corruption and misplaced records. It does not authenticate a publisher. Keep the original input data until you have checked coverage. No user cache is deleted.

* **Eligibility.** The normal planner writes the optional identity into the existing completion marker. A short result, changed data versions, missing CIP coverage, an endpoint session, decision-archive mode, Hong Kong and Swiss local-only inputs and photo-derived surface overrides are excluded. Export checks the marker, cell, frame, signature and SHA-256 of the plan. A failed check leaves the previous destination intact.
* **Storage.** A version 1 local pack uses the existing bake directory format and one native BCIP array section per plan. Export compares every decoded dtype, shape and byte with its source and restores the plans, stages, covers, tunnel openings and decks before publication. The reader caps the index at 8 MiB and individual cells at 32 MiB. These are local trusted files. The map cell archive and the plan and facts formats stay unchanged.
* **Validity.** The key binds the CIP release and build to the existing plan revisit key, including the cell, map and DEM versions, planning frames, signature, plan and fact formats, switch set and namespace. No new geometry, precision rule or native export is needed. The server checks that the archive is open and covers the cell without fetching it. The active run and revisit cache take priority, then the local pack, then ordinary baked packs and generation. A missing or damaged record falls through. No plan files are extracted on a hit.

### Measurement method

The following captures used the merged dev plan format 191, with the five earlier storage options enabled. Both photo experiments were off. Use the same fixed local archives, settings, `--steady --offline` and fresh cache recipe as the [reuse tests](#repeating-the-reuse-tests). Add `--env BNGE_CIP_REUSE=1 --env BNGE_CIP_PLANS=1` on both sides. Run once, export to the second fresh cache and repeat with the pack. The second cache starts with the same raw inputs and only the additional plan file.

* Manhattan used the z16 terrain and 3DEP road-height fixture, 3 km view, 6 GB limit, `--drive-at 100 --drive 24 --heading 28 --speed 14 --timeout 145`. Render at 95 and 145 s. Both sessions read all 16 initial LiDAR cells.
* Kansas used the small 8 km view, 4 GB limit, `--drive 40 --heading 0 --speed 24`. Render at 55 and 120 s.
* The host was Linux on an AMD EPYC 9V74 with a four-core quota, one OpenBLAS thread per process and warm OS file cache. Regression tests and rendering overlapped some runs. Timings start at teleport. Server CPU and gross Linux write bytes through grading use the sample closest to the first graded terrain message. Bytes are decimal MB. Motion counts use only the drive window. File generation and installation occurred separately.

### Size and read cost

The Manhattan run produced eight eligible cells. Five other plans lacked complete data. Kansas produced twelve eligible cells. For each set, seven alternating warm reads restored all plans from ordinary uncompressed NPZ files, the existing Zstandard revisit store and the level 5 BCIP file. The records were identical inputs for all three tests. Timings cover lookup, decoding and restoration of the in-memory plan objects. No road solving, downloading or game installation is included.

| Area | NPZ MB | Revisit MB | BCIP MB | NPZ CPU ms | Revisit CPU ms | BCIP CPU ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Manhattan | 5.00 | 2.63 | 2.29 | 68.7 | 73.4 | 73.4 |
| Kansas | 0.62 | 0.48 | 0.39 | 10.0 | 10.8 | 4.6 |

All warm reads measured zero bytes written. In Manhattan the main gain comes from avoiding first-time planning. The level 5 export itself took 0.19 s after generation, versus 0.06 s in Kansas. Raising the level to 17 saved only another 74 kB in Manhattan. A full cold generation still pays the solving cost. The two small fixtures cannot establish a planet-wide storage budget.

### WorldLab with pre-generated plans

One drive per configuration per location, with the source run followed by a fresh run using its pack.

| Measurement | Manhattan generated | Manhattan pack | Kansas generated | Kansas pack |
| --- | ---: | ---: | ---: | ---: |
| First terrain (s) | 10.96 | 12.08 | 1.83 | 2.42 |
| First graded terrain (s) | 53.01 | 26.60 | 3.74 | 4.38 |
| Grading stage (s) | 33.30 | 4.19 | 1.18 | 0.39 |
| CPU through first graded terrain (s) | 141.13 | 63.76 | 15.87 | 11.67 |
| Writes through first graded terrain (MB) | 433.49 | 254.97 | 38.76 | 21.40 |
| First road tile (s) | 77.46 | 52.80 | 5.36 | 5.13 |
| Full elapsed (s) | 156.0 | 157.1 | 120.9 | 125.8 |
| Full CPU (s) | 495.57 | 448.92 | 79.91 | 80.80 |
| Motion CPU (s) | 75.85 | 64.02 | 31.01 | 30.02 |
| Full writes (MB) | 1028.78 | 845.28 | 316.01 | 327.87 |
| Cancelled writes (MB) | 45.56 | 58.22 | 14.27 | 14.05 |
| Motion writes (MB) | 103.85 | 70.06 | 160.65 | 176.04 |
| Motion write calls | 2768 | 1701 | 6576 | 7206 |
| Run plan files | 13 | 5 | 12 | 0 |

Manhattan's five remaining plan files were all incomplete. Kansas created no loose plans on the packed pass, yet gross driving writes rose. This experiment optimises planning on dense first visits. It does not consistently reduce all disk traffic. The initial preview precedes the expensive grading step. Do not infer a faster first frame or lower physical SSD wear.

Both first graded terrain files matched their respective controls byte for byte. In Manhattan all six terrain-only renders, ten shared road surfaces and both shared blocks' final heights matched. One later block differed at 446,374 lawn/dirt samples. The control's photo arrived late while the packed run had the photo on time. Final JPEGs matched. The separate late-photo correction was off. WorldLab cannot verify grip or vegetation in the game. Both Manhattan drives lacked an offline DEM tile and ended with partial road coverage (11 versus 13 of 38) and 32 flagged edge steps. Kansas settled with all 37 road tiles on both passes and 14 versus 11 flagged edge steps. Scene coverage and timing varied, including 228 versus 213 distant tiles in Manhattan and 332 versus 314 in Kansas.

All six Kansas terrain-only renders, the geometry of 65 shared road surfaces and both shared final material grids matched. The terrain-only comparisons exclude traffic, roads, buildings and vegetation. Full scenes at fixed times are sensitive to which tiles have arrived.

A second fresh Manhattan startup pair ran in reverse order, packed first, with `--stop-after 80` and no driving. Graded terrain arrived in 28.61 s with the pack and 64.42 s with generation. All four Manhattan starts delivered the same first graded terrain bytes. Through grading, server CPU was 66.38 versus 157.64 s and gross writes were 253.53 versus 563.77 MB. By 80 s both had written about 640 MB and the packed run used more CPU (220.99 versus 202.20 s). Earlier grading lets other work start sooner, so the savings at that milestone do not predict the cost of a full session.


## Longer drives

### Why Kansas wrote more

In the earlier 40-second drive the packed server delivered seven blocks versus five. WorldLab could request another block just after committing one whose centre was still ahead of the car. At 24 m/s, close to 249 m along the route, the new centre was already at 384 m. The simulator requested 512 m next, then did the same near 1,024 m. This gave the two runs different generation workloads. WorldLab now follows the game's `centreAhead` guard and strict distance thresholds. This corrects the benchmark. The game already had that guard. The exact fraction of the earlier 15.39 MB increase attributable to extra blocks is unknown.

Two more costs showed up on longer routes. First, the game needs a live mesh and texture but may never reuse the persistent copy of a distant tile. With DRIVE enabled, a CIP worker building final anchor tiles above 2 m/s reads existing entries and skips new per-tile and bulk revisit copies. Spawn caching, shared geometry, quick previews, road detail and game output remain available. Second, missing elevation caused immediate repeated attempts to build the same far tiles. DRIVE now delays those attempts for 1, 2, 4, 8 and at most 10 seconds, per connection and anchor, with a bound of 256 keys. The delay applies only to distant builds reporting missing DEM. Nearby terrain can still request the data. No empty tile is committed.

### WorldLab results

Linux offline, one run per configuration, same pinned inputs as above. Each pair used the updated capture driver. For Kansas, compare the earlier server at `97c16cc` with these changes and DRIVE enabled. Both used BATCH, PACKS, DIRECT, OUTPUT, REUSE and PLANS with the same 12-plan pack. GROUND and DEFER_PHOTO stayed off. First run north from 38.85, -98.2 with `--small --drive-at 48 --drive 100 --speed 20 --heading 0 --timeout 183`. Restart each server with its own populated cache and repeat the first kilometre with `--drive-at 40 --drive 100 --speed 10 --heading 0 --timeout 177`, candidate first. Use the [offline setup](#repeating-the-reuse-tests) and omit `--rebuild`. CPU seconds sum the server process tree. Gross decimal MB include cancelled writes. Timestamps are rounded to the nearest available resource sample. Tests overlapped on a shared machine, so avoid interpreting individual wall times as speedups.

| Kansas | 2 km previous | 2 km DRIVE | Return previous | Return DRIVE |
| --- | ---: | ---: | ---: | ---: |
| First graded block (s) | 7.15 | 5.69 | 22.63 | 5.63 |
| Motion CPU (s) | 86.22 | 73.53 | 15.75 | 29.46 |
| Motion writes (MB) | 309.74 | 228.98 | 110.56 | 107.85 |
| Motion write calls | 18,135 | 14,605 | 5,717 | 5,350 |
| Total CPU (s) | 149.36 | 137.70 | 43.13 | 53.37 |
| Total writes (MB) | 495.09 | 408.49 | 201.64 | 214.81 |

* On the 2 km drive, finished distant tile records fell from 596 to 270 (85.55 to 36.03 MB of payload). The six cached base photos totalled 25.52 MB on both sides. Logged failures for five missing distant tile keys fell from 872 to 37. Both captures reached the edge of the available offline elevation and timed out. Heights matched across all six shared blocks. A refreshed photo corrected 30 of the first block's 1,048,576 materials (17 lawn to dirt and 13 back). The other five grids matched. All 94 shared road surfaces and six arrival terrain renders matched. Full scenes and earlier views differed while tiles loaded.
* Both return drives settled with all 37 road tiles. All four shared terrain grids, 66 surfaces and 12 isolated terrain renders matched. Both Kansas comparisons found unchanged floor, road and headroom. Both versions flagged eight terrain edge steps over 0.75 m on the first trip and 18 on the return. Rebuilding on a return visit cost more CPU and increased total writes. Keep DRIVE off for routes you often revisit.
* To isolate retention cost, seven alternating pairs wrote the same 48 already-built test tiles at three levels. Median CPU for writing fell from 211.52 to 159.61 ms and gross writes from 11.38 to 5.30 MB. All 48 game meshes were byte-identical. This excludes generation, streaming and the cost of later reuse.

### Manhattan detail and limits

Use the same switches with the 3 km view and 6 GB city setup at 40.7111, -74.0044, with `--drive-at 95 --drive 50 --speed 11 --heading 28`. All these runs read 16 of 16 LiDAR cells and used z16 terrain. The offline archive lacks DEM tile `15/9648/12316`. Keep incomplete plans out of the pack even when this means a later generation attempt.

* With `--timeout 170`, the previous server generating plans and the updated server with DRIVE and a local 8-plan pack reached graded terrain at 61.77 and 28.86 seconds. The initial preview took 12.15 and 14.08 seconds. CPU through grading fell from 149.28 to 76.30 seconds and gross writes to that point from 564.28 to 241.48 MB. Motion writes fell from 74.80 to 44.04 MB, while motion CPU rose from 78.73 to 84.78 seconds. Total CPU rose from 363.35 to 425.60 seconds and writes fell from 766.08 to 726.06 MB. At cutoff 6 versus 8 of 36 roads were ready. This compares the combined changes, including pre-generation.
* To isolate photo timing, replay the [late photo test](#replaying-a-late-photo) on the earlier city capture. Five runs using the same decoded image for both paths corrected 441,522 and 455,728 samples on two blocks. The late terrain file and changed masks matched the early ones byte for byte. JPEG decoding changes the input compared with the direct worker RGB. This is why the counts differ from the earlier 446,374-sample observation.
* With `--timeout 235` and the updated server on **both** sides, generating plans versus reading the pack gave 99.20 versus 37.71 seconds to grading and 8 versus 19 ready road tiles out of 36. Motion CPU rose from 89.32 to 165.84 seconds, gross motion writes from 118.35 to 146.11 MB, total CPU from 401.91 to 772.62 seconds and total writes from 723.33 to 901.64 MB. A separate packed pass competing with the test suite took 208.11 seconds to grading and finished only three road tiles. These are different amounts of work. There is no reliable whole-drive speedup here.
* The two shared blocks matched at every height sample. The starting terrain file matched at first grading and again after the same photo revision corrected 16,313 samples. The packed run then rebuilt both blocks after gas station pads arrived. The final photos were different. Final material counts differed at 859 and 414 of 1,048,576 samples respectively, including changes to asphalt. Full-scene parity is unproven. Both captures flagged 32 terrain-edge steps over 0.75 m. WorldLab flagged three versus five low road surfaces and two high ones on each side. These checks include sidewalks and missing tiles can affect them. Resolve coverage and check the same fully loaded ground against independent elevations before claiming better absolute accuracy. No geometry was simplified for storage.

## Adaptive retention

Turn on `BNGE_CIP_ADAPTIVE=1` for a mix of new roads and repeat trips. It includes DRIVE. Turn both off for regular retention. These are experimental admission rules. Normal cache limits and eviction still apply.

* While moving faster than 2 m/s, read existing hits. For a newly rendered anchor tile, admit the finished result if the render thread used at least 30 ms of CPU or the tile lies within 1,024 m of a recently restored detailed photo centre. Two distinct centres in the recent history expand this radius to 2,048 m. A wait for I/O does not make a tile expensive. Timing can change what is kept, never the cache key.
* Each anchor remembers at most 16 successful, current photo restores. The existing photo cache supplies the evidence across restarts. No route log or per-hit counter goes to disk. A return can cost extra writes while it populates the finished cache. A photo miss or eviction can leave a familiar route looking new.
* Normal completeness checks still apply. A promotion uses the bulk finished format only, skipping a duplicate single-tile NPZ. Stationary, quick and global tile retention is unchanged. A worker waits five seconds before speculatively replanning a cell missing elevation, tracking up to 64 such cells in RAM. Direct requests and completed shared plans remain available immediately.
* JPEG quantisation can move pixels across the lawn and snow thresholds. On a completed photo, run the native classifier before JPEG loss and save its two bit planes in the same photo record. On a hit, apply those decisions only to eligible samples of the **current** terrain. Preserve roads, holes and native dirt, and require an available destination layer. Adaptive JPEGs have a separate version in the photo key. Switching modes can incur a fresh render and keep both versions until eviction. A missing or wrong-length mask inside a record falls back to the decoded photo. Before DDS linking, six Kansas photo records grew from 25.52 to 25.68 MB in total.

### Earlier repeat-drive measurements (1,024 m window)

WorldLab offline, one fresh server per visit, same cache within each series. The starting caches contained source data and the previous 20-plan archive, with no generated revisit entries. Full and DRIVE used the preceding PR server (`913db08`). Adaptive used this change. All used BATCH, PACKS, DIRECT, OUTPUT, REUSE and PLANS, with GROUND and DEFER_PHOTO off. The initial Kansas and city runs preceded a fix to return touched material IDs as bytes like the native classifier. The second Kansas series used the corrected build. The drive runs kept modes separate and preceded the final photo key separation.

Start each series with its own source cache and the local CIP archive (`2026-12-16.0`, build `201352aeb0de6437`). Add the server flags with `--env`, including the local archive as `BNE_V2_CIP_URL`. For the next visit change only the output directory, keeping that series' cache. These are the route arguments for `python tools/worldlab capture`.

```sh
38.85 -98.2 --small --steady --offline --setting viewDistanceKm=3 --drive-at 30 --drive 100 --speed 32 --heading 0 --timeout 155 --extra=--pin=off
40.7111 -74.0044 --quick --steady --offline --setting maxRamGb=6 --setting viewDistanceKm=3 --drive-at 100 --drive 65 --speed 11 --heading 28 --timeout 214 --extra=--pin=off
```

Kansas, 3.2 km north. CPU is server process time during motion. MB are gross Linux write charges, including subsequently cancelled writes. These counters do not measure SSD wear. Restores count tiles reported by bulk restore over the whole run.

| Retention | Visit | Motion CPU (s) | Motion MB | Whole run MB | Restores | Road tiles at cutoff |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full | 1 | 89.35 | 413.78 | 611.71 | 0 | 37/37 |
| DRIVE | 1 | 86.54 | 343.14 | 540.89 | 0 | 37/37 |
| Adaptive | 1 | 106.01 | 340.41 | 539.08 | 0 | 37/37 |
| Full | 2 | 55.12 | 253.68 | 367.54 | 648 | 37/37 |
| DRIVE | 2 | 69.59 | 267.49 | 369.97 | 216 | 37/37 |
| Adaptive | 2 | 76.43 | 297.30 | 410.03 | 240 | 37/37 |
| Adaptive | 3 | 59.57 | 215.03 | 322.72 | 528 | 35/37 |

The first visit kept 35.59 MB of finished tiles under adaptive retention, 102.00 MB under full retention and 32.21 MB under DRIVE. First graded terrain took 4.15, 3.09 and 3.71 seconds respectively. Adaptive cut logged speculative planning failures from 163 to 10 and far tile failures from 336 to 18 versus full. Four elevation tiles were missing. None settled. The second adaptive visit paid for promotion, growing from 251 to 538 finished records. The third did less work but also delivered two fewer road tiles.

Both controls changed 5,174 ground samples on the first return. The two affected blocks had identical final JPEGs across visits. Adaptive changed zero heights or materials across ten shared 1,024² blocks on each return. All 122 and 120 shared road surface payloads respectively matched. These checks compare common outputs, so a missing tile cannot count as a match.

### Elevation coverage and urban detail

A second paired Kansas series added public Mapterhorn cells to both offline fixtures. These supplemental files came from the public endpoint and were not independently version-verified. The third and fourth visits allowed 205 seconds each. The fourth added the two main missing cells (`14/3723/6266` and `15/7450/12535`) and neighbours. This is a coverage test with warmer caches.

| Visit | Full CPU (s) | Adaptive CPU (s) | Full MB | Adaptive MB | Roads, full / adaptive | Far tiles, full / adaptive |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| 1 | 74.13 | 77.27 | 268.97 | 243.78 | 37/37 vs 36/37 | 0/209 vs 223/239 |
| 2 | 79.32 | 83.96 | 278.17 | 297.98 | 37/37 both | 255/257 both |
| 3 | 54.37 | 59.07 | 223.13 | 237.69 | 37/37 both | 255/257 both |
| 4 | 50.47 | 56.81 | 220.19 | 227.25 | 37/37 both | 257/257 vs 239/239 |

Both fourth visits settled. Adaptive retained 88.65 vs 102.71 MB of finished tiles. It cost an extra 6.34 CPU seconds and 7.06 MB during motion. First grading took 9.98 vs 9.99 seconds. The drive did not establish a general CPU or load time win. The first three visits did not settle, runs overlapped on a shared Linux host, and the streams requested different distant sets even on visit four.

The fourth visits matched on all 132 shared road surfaces, with no floor, drawn road or headroom change in WorldLab. The active material map matched. Across nine common blocks the old control still differed by the same 5,174 samples. The third and fourth adaptive visits agreed at every shared height and material sample. Two vegetation tiles and the distant ground sets differed between servers. Offline inputs were still incomplete. Even a settled control reported a missing road elevation cell and nine edge steps above 0.75 m in 504 probes.

In Lower Manhattan (715 m, z16 terrain), both visits prefetched all 16 LiDAR cells. CPU fell from 161.45 to 71.92 seconds and writes from 187.63 to 84.10 MB during motion. Only 12 then 9 of 40 road tiles arrived. First grading slowed from 34.23 to 90.06 seconds. Neither run settled. The two shared blocks matched in height. One had 859 different material samples in the final files. The return delivered the exact terrain and JPEG of the first visit at 62.42 seconds. On the first visit a road tile then supplied gas station pads and the block was rebuilt. The return did not reach that revision. The final photos differ. Both runs flagged roads above and below ground and steps at the block edge. Preserve updated pads instead of forcing old ground to match.

This tests reuse and consistency, not surveyed accuracy. Prefer full retention on frequent loops with ample cache space. Use DRIVE for one-way exploration. Try adaptive for a mix, measuring the cost of the first return. Keep the existing CDN and raw fallback paths. Use the missing elevation IDs to extend coverage and check any new road-plan export for completeness before distributing it. No in-game validation yet.

## Regional packs and repeat visits

### Building a candidate

Use a dedicated, trusted preparation cache with the intended release's inputs, a local CIP archive and the matching native server module. Keep the cache separate from player sessions. The example pins the pilot versions. Change all the identifiers together for a different source build. Start with a clean environment so unrelated experimental options cannot affect the planner.

```sh
.venv/bin/python tools/prepare_cip_region.py --cache "$SEED" --archive "$ARCHIVE" \
  --build 201352aeb0de6437 --map-release 2026-12-16.0 --release 0.0.13 \
  --bbox 40.7111,-74.0044,40.71678,-74.00043 >run.json
RUN=$(.venv/bin/python -c 'import json; print(json.load(open("run.json"))["run"])')
.venv/bin/python tools/build_cip_region.py "$RUN" --output "$NEW_REGION" \
  --release 0.0.13 --bbox 40.7111,-74.0044,40.71678,-74.00043 --require-complete
```

* Preparation runs the offline player planner over intersecting cells and its usual neighbours. Review `errors`, `missing`, `missing_elevation` and `capped`. Replenish the pinned inputs and prepare again. A child request can be missing even if a coarser parent renders successfully.
* Pass one or more finished `<cache>/plans/<run>` directories from compatible builds to the exporter. It reads **all** eligible plans from those runs and all fresh standard packed Mapterhorn mirrors in the corresponding caches for the requested release. Keep the caches small and region-specific. By default `--bbox` checks requested road cell IDs only. Add elevation zooms and a ground filter to check exact grid coverage. This check does not trim the packs or prove that the halo, elevations, source versions or LiDAR coverage are complete. Use [separate export bounds](#smaller-regional-exports-and-return-visits) to limit the payload. Check the skipped cells and exact input identities before distribution.
* The output must be new. It contains `manifest.json` and a `bake` directory. The manifest gives absolute byte offsets, lengths and SHA-256 for each range plus whole-file hashes. The exporter compares each decoded elevation against its source bit for bit, rejects conflicting duplicates and retains the smaller of the original and recompressed F32Z. Grids are 512 × 512 float32. Their original 30-day clock continues across export and installation.
* For a local trial, verify a trusted manifest and every installed file before placing `bake/cip-plans.cipp` and `bake/cip-elevation.cipe` under a fresh cache root with the server stopped. Enable PLANS and ELEVATION together. Plan identity checks still apply. A regular mirror takes precedence. Elevation reads require matching release, decoder, source, filter and XYZ. Hits avoid mirror extraction. Expired or invalid records fall back to the ordinary inputs. Endpoint sessions and decision namespaces bypass packed elevation.
* No automatic downloader, new public endpoint or CDN rollout is included. Hashes detect damage but do not authenticate the publisher. Production needs verified source provenance and redistribution rights, a trusted release manifest, refresh before expiry and fallback coverage. Retain the original map and LiDAR inputs. No pack replaces the live scene builder.

### Photo restore costs

Under ADAPTIVE the server can keep a 1,024 or 2,048 px packed JPEG terrain texture as a separate DDS file. The live and retained DDS can share a filesystem inode. With REUSE enabled too, a paired JPEG can also share an inode. The server leaves the source timestamp alone so the game keeps using the newer DDS. Check the staged DDS size and SHA-256 before publication, copy when a link fails and repaint on corruption. Other volumes or unsupported configurations can still use the compact record. Adaptive photo key version 2 can require one fresh render. Old entries expire under ordinary eviction.

On Linux, `tools/benchmark_cip_output.py CACHE --runs 7 --repeat` alternated compact and linked restores. All restored bytes matched. Median CPU for six Kansas textures fell from 106.9 to 22.6 ms and for four Manhattan textures from 60.2 to 15.6 ms. Payload writes fell from 33.55 and 22.37 MB respectively to zero. Filesystem metadata still costs writes. Retaining the ready DDS after the game files are gone cost about 9.8 MB extra across the six Kansas records. Measure on the actual game filesystem before enabling broadly.

### Regional trial in WorldLab

This offline pilot used saved inputs and supplemental public Mapterhorn tiles in separate test caches. The supplements could not be verified against the pinned release. **Do not publish these fixtures.** The Manhattan preparation covered all four requested road cells, skipped five surrounding cells and still reported one missing elevation input (`16/19309/24647`). Three requested Kansas cells passed the road check. The wider drive requested additional missing children. An empty missing-road list does not eliminate the need for raw fallback.

| Region | Old → new complete plans | Plan MB | Elevation grids | Loose F32Z MB | Packed elevation MB |
|---|---:|---:|---:|---:|---:|
| Kansas | 12 → 21 | 0.64 | 569 | 82.08 | 66.63 |
| Lower Manhattan | 8 → 11 | 3.94 | 851 | 112.28 | 94.66 |

A combined export of prepared inputs took 12.49 s elapsed, 10.23 CPU s on Linux. This excludes acquisition and planning. Both packs together used 165.87 MB excluding the manifest. All 20 earlier road records remained byte-identical. All 1,420 decoded grids matched the mirrors. Those samples would occupy 1,489 MB uncompressed. This says nothing about the size of an entire country's inputs or a production CDN hit rate.

Compared with PR commit `6b4ee15` using the previous 20-plan pack and populated decoded mirrors. Both enabled BATCH, PACKS, DIRECT, REUSE, OUTPUT, PLANS and ADAPTIVE. The new server enabled ELEVATION and started without loose decoded mirrors. Each visit started a fresh server with the previous visit's cache. The city pack grew from 10 plans and 779 grids to 11 and 851 between visits. Pack installation is outside the counters.

Use WorldLab capture with `--steady --offline --setting viewDistanceKm=3 --extra=--pin=off` and the build and map release above. Kansas used `38.85 -98.2 --small --drive-at 30 --heading 0 --drive 100 --speed 32 --timeout 175` (195 on visit four). Manhattan used `40.7111 -74.0044 --quick --setting maxRamGb=6 --drive-at 100 --heading 28 --drive 65 --speed 11 --timeout 255`. Motion columns are server process-tree CPU seconds and gross Linux write MB including cancellations. They are not physical flash wear. Runs overlapped other work. Only the fourth Kansas pair started together. Treat these as observations, not isolated effects of a single switch.

| Route and visit | Previous CPU s | New CPU s | Previous MB | New MB | Final road progress, previous → new |
|---|---:|---:|---:|---:|---|
| Kansas 1 | 83.13 | 99.01 | 316.26 | 306.64 | 37/37 both |
| Kansas 2 | 100.65 | 70.71 | 296.51 | 288.85 | 37/37 both |
| Kansas 3 | 63.75 | 56.16 | 218.40 | 198.21 | 37/37 both |
| Kansas 4 | 53.38 | 45.35 | 234.90 | 181.89 | 37/37 both |
| Manhattan 1 | 136.93 | 177.44 | 158.86 | 369.90 | 13 → 16 of 40 |
| Manhattan 2 | 66.69 | 130.49 | 50.23 | 122.32 | 9 → 15 of 40 |

* On Kansas visit four both settled with 257/257 distant tiles. Whole-session writes fell from 330.01 to 253.39 MB. Retained finished tiles grew from 87.65 to 101.77 MB. All 134 shared road surfaces, ten shared terrain grids, material maps, final photos and eight rendered views matched. WorldLab still found one changed far bridge and four skyline objects outside those comparisons.
* All Manhattan captures prefetched 16/16 LiDAR cells. None settled. On the return, the first five distinct road geometry messages covered the same keys by 112.06 vs 74.75 s. Nearest process samples were 176.66 vs 159.76 CPU s and 102.07 vs 101.39 MB. The ten shared surfaces arrived by 247.99 vs 195.85 s and matched. The newer build delivered eight additional surfaces. Geometry messages and the final road progress counter measure different things. Full-session cost **rose** from 371.79 to 507.12 CPU s and 224.22 to 309.18 MB.
* Shared height grids matched. On the first city drive, 905 material samples differed on two blocks with identical JPEGs and different gas-station pad rebuild timing. Those blocks matched on return, when 36 samples differed on another block with different photos. Comparing the new city runs to each other still found 905 material differences. Do not overwrite newer road or pad edits to force equality.
* First grading was slower on the initial visits (2.77 → 19.63 s in Kansas, 24.49 → 66.71 s in Manhattan). On return Manhattan grading took 30.88 → 20.62 s. Offline sources were missing and some plans stayed provisional. Terrain edge warnings remain in both areas and WorldLab flagged city walks above or below ground. The trial shows fidelity for shared instructions, not surveyed accuracy, universally faster starts or parity across a finished city. Test in BeamNG.drive before enabling by default.

## Manhattan road inputs and forecourt corrections

### Preparing more of the region

The preparation tool also collects completed road specifications and level ranges. Add `--road-inputs` for newly generated joined road layers and building wall segments. Use a fresh preparation cache so existing mirrors do not hide work. Start with the versions and environment in [Building a candidate](#building-a-candidate).

```sh
BOX=40.692,-74.026,40.737,-73.982
.venv/bin/python tools/prepare_cip_region.py --cache "$SEED" --archive "$ARCHIVE" \
  --build 201352aeb0de6437 --map-release 2026-12-16.0 --release 0.0.13 \
  --bbox "$BOX" --road-inputs --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 >run.json
RUN=$(.venv/bin/python -c 'import json; print(json.load(open("run.json"))["run"])')
.venv/bin/python tools/build_cip_region.py "$RUN" --output "$NEW_REGION" \
  --release 0.0.13 --bbox "$BOX" --ground-filter 1 \
  --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 --require-complete
```

Check the reported ground filter against the intended client. For exploration, omit `--require-complete` and inspect `coverage.missing` and each zoom under `coverage.elevation`. The strict command rejects an absent road cell, wrong filter or missing child grid even when a parent exists. A complete box can still lack neighbouring inputs. Inspect the preparation report too.

Place the optional `bake/cip-facts.cipf` alongside the other verified files. The PLANS switch enables this reader. Joined layers require matching cache keys and neighbour stamps. Street widths use the original float32 wall segments and rebuild their spatial index locally. Missing, damaged or incompatible records fall back to normal processing. Preparation and player builds need matching source identities. A code change can invalidate derived records.

| Lower Manhattan experiment | Road plans | Elevation grids | Joined layers | Wall sets | Specs | Ranges | Packed MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| Earlier PR | 11 | 851 | 0 | 0 | 0 | 0 | 98.60 |
| WorldLab candidate | 11 | 952 | 164 | 104 | 129 | 68 | 199.37 |
| Wider export only | 11 | 1,126 | 164 | 107 | 137 | 69 | 219.26 |

Totals exclude manifests. In the wider export the additional road inputs took 89.02 MB for 464.98 MB uncompressed. Joined layers alone used 71.94 MB. The 11 road plans stayed byte-identical. All 851 earlier elevation grids decoded identically. The wider export combined compatible runs and took 20 s from prepared files. The last preparation pass alone took about 4.5 minutes. All 12, 30 and 108 in-box elevation tiles were present at zooms 14, 15 and 16 respectively. The rest include neighbouring inputs. Road plan `14_4822_6161` remained unavailable. Wider preparation still encountered missing map and elevation sources. The strict command above would reject this trial.

The pilot supplemented preparation with a public Mapterhorn tile, then 184 more for the wider study. These were outside the raw drive fixtures. Their provenance against release 0.0.13 is unverified. Keep these experiments local. For CDN evaluation, start with verified road plans and demand-loaded ranges where the avoided computation justifies their transfer. A complete install of the driven candidate added 100.76 MB before the first start. Avoid distributing the entire halo by default.

### What changed during a drive

* With ADAPTIVE and installation receipts, the server can postpone another incomplete road retry after two identical results and a confirmed skin. The [next experiment](#smaller-regional-exports-and-return-visits) also adjusts the first retry under load. The wait is capped at 120 s and can delay the discovery of late data. Changed results, pending exact work, deck guards and swaps retain their safeguards.
* With ADAPTIVE, late gas station asphalt can join a pending detailed photo revision. It uses the worker's terrain lattice, preserves holes and removes grass candidates under the new paint. Changes involving height, other pad types, provisional blocks, snow or missing asphalt still need the normal rebuild. If the photo does not arrive, the normal rebuild becomes eligible 15 s after the last pad change.

### Lower Manhattan WorldLab results

Compared with PR head `8c83869` on Linux. Both versions used the same raw fixture, 37 bathymetry inputs, local CIP archive and versions above. Each started with a fresh generated cache and the corresponding pack already installed. Restarted each server on its own cache for visit two. Enabled `BNGE_CIP_` options BATCH, PACKS, DIRECT, OUTPUT, REUSE, PLANS, ADAPTIVE and ELEVATION. Used `tools/worldlab capture 40.7111 -74.0044 --quick --steady --offline --setting maxRamGb=6 --setting viewDistanceKm=3 --drive-at 100 --drive 65 --speed 11 --heading 28 --timeout 255 --extra=--pin=off` with separate cache, output and server paths. All runs prefetched 16/16 LiDAR cells. The 715 m drive is one observation per configuration. Jobs overlapped on a shared host. Some 3DMR models downloaded even with the offline flag. Startup times include these conditions.

| Measure | First, previous | First, candidate | Return, previous | Return, candidate |
|---|---:|---:|---:|---:|
| Anchor ready, s | 12.15 | 6.80 | 5.43 | 8.49 |
| First grading, s | 24.75 | 17.40 | 13.48 | 23.26 |
| First road message, s | 50.82 | 48.24 | 37.69 | 56.77 |
| Terrain ready message, s | 118.90 | 137.20 | 117.18 | 125.69 |
| Moving CPU, s | 208.89 | 130.37 | 198.07 | 199.51 |
| Moving writes, MB | 166.56 | 120.43 | 119.13 | 125.46 |
| Session CPU, s | 745.73 | 629.37 | 627.63 | 614.08 |
| Session writes, MB | 944.80 | 776.41 | 320.65 | 298.76 |
| Distinct road keys delivered | 22 | 26 | 22 | 34 |
| Final road progress of 40 | 17 | 21 | 17 | 29 |

Gross process write bytes include cancelled writes and exclude installation. They do not measure SSD wear. CPU sums server processes. Earlier previews did not guarantee earlier full terrain readiness. On return the candidate spent slightly more during movement and had slower initial loading. For the same 22 common road keys the last first delivery moved from 251.82 to 214.78 s on cold start and 252.28 to 176.01 s on return. Nearest return process samples fell from 612.83 to 425.27 CPU s and 317.44 to 254.78 MB. These are cumulative readings including other concurrent work. Road job CPU fell from 270.7 to 204.9 s cold and 279.0 to 257.9 s on return. All traced road tiles were incomplete. No session settled.

After two visits the map mirror shrank from 141.67 to 75.46 MB and loose width files from 72.35 MB to zero. The revisit store fell from 145.45 to 126.69 MB. Compare these directory savings with the larger initial pack. Some joined records cannot be reused until neighbouring stamps match.

The previous first and return visits differed at 75 material samples. Both new visits applied two forecourt updates with photos and skipped full gas station rebuilds. The four shared final blocks matched across both new visits and against the previous return. The earlier cold run still differed from the new cold run at 75 of 4,194,304 samples, including 47 on a block with a different photo. Every shared height grid and normalized road surface matched. Six terrain-only images matched pixel for pixel at 800 × 450. Two full-scene views changed as additional objects streamed in. WorldLab still warned of 45 terrain-edge steps out of 504 points and road height offsets, including nine below-ground findings on the new return versus five previously. The extra roads complicate that comparison. This experiment does not establish surveyed accuracy or BeamNG.drive performance.

## Smaller regional exports and return visits

### Choose the inputs before distributing a region

A change to the external 3D model setting was enough to give the player different plan and joined-layer keys in this trial. Build with the intended player settings. New preparation runs write `cip-profile.json` with the CIP build, map and elevation releases, plan marker and code key. The exporter refuses conflicting profiles and mixtures of labelled and unlabelled runs. Earlier unlabelled runs can still be exported together. A missing profile cannot pass a profile check.

```sh
export BNE_3DMR=off
BOX=40.7111,-74.0044,40.71678,-74.00043
PREPARE=.venv/bin/python
"$PREPARE" tools/prepare_cip_region.py --cache "$SEED" --archive "$ARCHIVE" \
  --build 201352aeb0de6437 --map-release 2026-12-16.0 --release 0.0.13 \
  --bbox "$BOX" --road-inputs --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 >run.json
RUN=$("$PREPARE" -c 'import json; print(json.load(open("run.json"))["run"])')
"$PREPARE" tools/build_cip_region.py "$RUN" --output "$NEW_REGION" \
  --release 0.0.13 --bbox "$BOX" --ground-filter 1 \
  --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 --require-complete \
  --elevation-bbox 40.679,-74.048,40.746,-73.958 \
  --road-input-bbox 40.6475,-74.091,40.780,-73.917
"$PREPARE" tools/prepare_cip_region.py --cache "$SEED" --archive "$ARCHIVE" \
  --build 201352aeb0de6437 --map-release 2026-12-16.0 --release 0.0.13 \
  --check-manifest "$NEW_REGION/manifest.json"
```

The check compares the local software and configured releases to the manifest before copying the pack. It does not authenticate the manifest, verify the payloads, check ground filter coverage or replace the runtime checks. The compact pilot passed with the model switch off and failed with it on. Keep the original data available.

Each optional export bound selects whole intersecting XYZ tiles, using the same longitude wrapping as the server. Road input bounds apply to specifications, ranges, walls and joined layers. All eligible plans are retained. Grid coverage is checked **after** selection. Provide extra space for lookahead and neighbours. A small selection can increase fallbacks and subsequent writes even when the central box passes.

| Local preparation | Elevation grids | Road inputs | Complete plans | Packed MB |
|---|---:|---:|---:|---:|
| Full matching run | 845 | 379 | 10 | 183.76 |
| Driven route | 628 | 379 | 10 | 156.60 |
| Compact export only | 406 | 212 | 10 | 83.44 |

The driven export used `--elevation-bbox 40.6475,-74.091,40.780,-73.917` and no road input bound. The compact export used the command above on a second clean preparation. Both retained all four requested plan cells and all twelve requested grids across three zooms. Compared with the full run, every retained elevation grid matched after decoding and every retained road input and plan matched byte for byte. Preparation took 122 and 171 s respectively on a shared host. Checksums cover the payloads and the individual byte ranges. The one supplemental public elevation tile from the previous pilot still needs release verification. These sizes exclude the manifest, the underlying archive and raw data.

### Restore grids requested outside the box

Drive the trimmed pack in WorldLab with a clean, dedicated lab cache. Start with no loose decoded mirrors. An offline replay may miss requests if the underlying source is unavailable. The next export can use the relative filenames of the loose mirrors as a list of additional inputs. Old or unrelated entries can overstate demand. Use a synthetic route and keep player caches private.

```sh
.venv/bin/python tools/build_cip_region.py "$RUN" --output "$REPLAY_REGION" \
  --release 0.0.13 --bbox "$BOX" --ground-filter 1 \
  --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 --require-complete \
  --elevation-bbox 40.6475,-74.091,40.780,-73.917 \
  --elevation-replay "$LAB_CACHE"
```

Only the original preparation directories supply bytes. The exporter preserves the source, filter, tile identity and freshness checks. The manifest reports how many mirror keys the drive requested, how many additional grids were included and how many requests could not be filled. `--require-complete` applies to the requested box and zooms. Check the replay counts separately.

After two trial visits the clipped route had accumulated 27.22 MB of decoded mirrors. With the final code and a fresh preparation, replay selected 180 extra grids from 184 observed keys. Four were unavailable. This grew the pack from 156.48 to 179.72 MB, including 89.996 MB for 808 lossless elevation grids (847.25 MB as float32), 86.23 MB for 371 road inputs and 3.51 MB for ten plans. The road inputs comprise 163 joined layers, 88 specifications, 87 walls and 33 ranges. Six surrounding plan cells remained incomplete. Preparing the final region took 148 s and exporting it with replay took 16 s with local sources. The input counts vary between preparation runs. Measure both installed size and cache growth. A larger installed pack also costs more to download and replace.

### Where the server saves work

With REUSE the worker can keep private building and wire meshes, intermediate JSON, the final road description and the inputs for draping the roadway in memory until it compares them to the published files. Deck partitioning still reads its private file. Changed or damaged destinations are replaced atomically. The game still gets ordinary files. In four alternating pairs of batches, each with five samples of ten identical forced rebuilds after the first publication, median CPU was 264 vs 259 ms and median elapsed time was 269 vs 284 ms. Timings varied. Gross writes fell from 5.12 MB to zero and write calls from 60 to zero per ten rebuilds. The five files matched by SHA-256. The fixture used two drawn building meshes and one collision mesh. It isolates the writer and excludes normal scene generation.

With ADAPTIVE and REUSE an incomplete tile that used at least three content CPU seconds can yield to unsent nearby roads. Both content and surface must be incomplete. The client must confirm installation before its initial three-second retry expires. The first retry can then move to 24 s from completion. Missing receipts, deck guards and pending exact work keep the original behaviour. A second identical confirmed result can still wait up to 120 s. The delay can postpone late improvements. These guards were exercised with synthetic worker results. The model-disabled WorldLab drives did not exercise the same failure pattern as the earlier city trial.

### Lower Manhattan return visits

These are individual observations on a shared Linux host. Other preparation and test jobs overlapped some captures. The comparison changes both the code and the installed pack. Each series copied the same offline source fixture and removed generated plans, blocks, decoded mirrors and revisit files for its first start. Returns restarted the server with the preceding cache. All used external models off (`BNE_3DMR=off`) to prevent remote model requests. All 16 LiDAR prefetch cells loaded. This is a prepared local start, excluding downloads and pack installation.

* Previous used `4e7340a` with the earlier 199.37 MB pack prepared with different model settings. It logged no packed plan hits on the first drive.
* Trial used the matching 156.60 MB route pack and an intermediate in-memory mesh writer.
* Final used the 179.72 MB pack with replay, with the writer returning encoded bytes directly. A separate profile check passed with external models off and rejected the pack with them on.

Use the same offline archive, releases and CIP build as above, with BATCH, PACKS, DIRECT, OUTPUT, REUSE, PLANS, ADAPTIVE and ELEVATION enabled. The capture settings after selecting the cache and output directories were

```sh
.venv/bin/python tools/worldlab capture 40.7111 -74.0044 --cache "$DRIVE_CACHE" --out "$CAPTURE" \
  --quick --steady --offline --setting maxRamGb=6 --setting viewDistanceKm=3 --drive-at 100 \
  --drive 65 --speed 11 --heading 28 --timeout 210 --extra=--pin=off
```

Time columns are seconds. CPU sums server processes. MB are decimal Linux gross server writes including cancelled writes. These counters do not measure physical SSD wear. Motion covers the nearest samples to the 65 s drive (715 m). Totals include loading and the wait after driving. Preview, grade, first road tile and terrain ready are separate milestones. Surfaces count distinct delivered road skins.

| Series and visit | Preview | Grade | First road | Terrain ready | Motion CPU | Motion MB | Total CPU | Total MB | Surfaces |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Previous 1 | 11.06 | 56.52 | 70.08 | 118.3 | 214.79 | 202.79 | 640.0 | 937.23 | 44 |
| Previous 2 | 5.45 | 14.26 | 6.95 | 115.24 | 186.15 | 188.26 | 514.16 | 362.89 | 61 |
| Trial 1 | 12.08 | 26.81 | 48.49 | 123.02 | 164.69 | 151.14 | 606.18 | 823.68 | 33 |
| Trial 2 | 10.66 | 25.36 | 13.2 | 116.19 | 182.7 | 152.35 | 512.77 | 386.12 | 61 |
| Trial 3 | 12.22 | 34.05 | 16.89 | 116.0 | 152.85 | 130.81 | 444.39 | 328.17 | 61 |
| Final 1 | 12.05 | 31.29 | 58.28 | 135.58 | 146.46 | 135.97 | 617.37 | 783.22 | 28 |
| Final 2 | 6.63 | 20.65 | 10.66 | 117.83 | 204.69 | 174.2 | 547.84 | 397.55 | 61 |

**Cold start.** Grading and the first road arrived earlier. The first preview and terrain-ready event came later. When each server had sent all 28 road keys common to the two cold runs, the previous build had used 551.11 CPU s and written 888.50 MB after 176.27 s. The final build used 607.67 CPU s and wrote 777.52 MB after 218.61 s. These nearest samples include other server jobs, and the earlier run also delivered additional roads. Lower motion totals alone overstate the benefit. The final cold run did less road work by the cutoff. No general CPU or load-time win follows from these runs.

**Return.** Both versions delivered the same 61 road keys. The last shared key arrived after 167.22 vs 185.61 s, by which point the server had used 406.11 vs 482.60 CPU s and written 340.27 vs 372.06 MB. The final version wrote 7.5% less during motion but used 10.0% more CPU during motion and wrote 9.5% more overall. The first drive left fewer roads available for reuse. The third visit in the intermediate trial shows what a fuller cache can do. It cannot establish third-visit performance for the final version.

The worker traces reported a job without a matching dispatch near shutdown on the second trial visit and three on the final return, plus ambiguous matches on the third trial visit. The results above use independent Linux process samples and WorldLab deliveries. Do not use the worker traces for definitive CPU attribution. Road markings, placed items and signs remain expensive. Compare repeated drives with equal starting road coverage before extending retention.

**Storage and transfer.** After two visits the final series had three loose elevation grids (0.54 MB), compared with 27.22 MB in the clipped trial and 0.68 MB previously. Including the three installed packs and these mirrors, the total was 180.26 MB vs 183.82 MB for the clipped trial. This leaves only about 3.56 MB of net savings for that subset. The final loose map mirror held 79.43 MB vs 146.88 MB previously. Other cache directories and missing roads also affect the footprint.

The final drives logged six and nine packed plan hits, covering five distinct plan cells in total. Those five payload ranges alone occupy 1,586,401 bytes plus a 916-byte pack index. This is a lower bound for an on-demand plan trial, excluding transfer overhead, other inputs and fallbacks. Measure downloads separately. Keep the full source service available. The pilot supports regional preparation with matching versions and selective delivery. It does not justify replacing the CDN or shipping the entire pack to every player.

**Visual checks.** In all ten pairs the four shared final 1024 × 1024 grids matched at every height and material sample. The four final photos and all shared road surface descriptions matched. Comparing previous and final for the same visit, terrain appearance, normals and height renders at 87 and 203 s were pixel-identical. Comparing first visit to return, 1,346 of 360,000 pixels differed in the early terrain appearance in each series. The later terrain views matched. Full scenes still differed, with fewer roads and buildings on the final cold visit and differences in signs and skyline on return. This verifies shared output against the previous PR under matching drive settings. It does not establish accuracy against field measurements or the full raw online service.

Only the third trial visit settled. Offline source gaps remained. On both final visits WorldLab flagged steps at 45 of 504 points along the terrain edge. On return it also flagged 11 surfaces over 10 cm below ground and two over 60 cm above it without a deck. These counts match the previous return. Keep the experiments off by default pending controlled CPU, coverage, visual and in-game testing.

## Route shields and temporary road surfaces

### What the server can reuse

US route shields need nearby junctions and the weekly route membership index. One profiled Manhattan search sequence covered 42 cells and a second covered 36, enough to overflow the old 32-cell cache. With `BNGE_CIP_ADAPTIVE=1` each source keeps up to 96 lists of candidate signs, including known empty cells. It still clips, thins competing signs and checks for existing signs on each request. Changing the membership index clears the in-memory lists. All modes now reuse the road specifications while scanning consecutive features from one layer. Speed sign rows also share work across styles with the same rounding rule. Drawing, units and country rules stay separate.

For persistent reuse the adaptive reader requires a pinned membership digest, matching code and map versions and the same immutable CIP road sources in the central cell and all eight neighbours. It checks the regional file, then local revisit storage, then builds live. A degraded membership snapshot bypasses reuse. Missing roads, fallback sources and incomplete reads cannot populate a regional record. Keep the live sources available even inside the prepared area.

To repeat this export, start with the previous preparation command, a fresh seed and a locally verified US route membership index. Add `--shield-bbox 40.662,-74.070,40.765,-73.941` to `prepare_cip_region.py`. This separate box includes competitors beyond the route. Check `shields.requested`, `shields.prepared` and `shields.missing` in the output. The optional shield pass does not download a new index. Export without the two optional clipping bounds to retain the full result. If provided, `--road-input-bbox` also clips shield cells. `--require-complete` does **not** require complete shield coverage.

| Offline Manhattan export | Count | Payload bytes before packing | Packed payload bytes |
|---|---:|---:|---:|
| Joined road layers | 163 | 403,849,819 | 71,594,242 |
| Building walls | 87 | 31,487,408 | 13,634,690 |
| Road specifications | 107 | 18,266,355 | 1,161,284 |
| Level ranges | 33 | 457,995 | 35,056 |
| Route shield cells | 18 | 41,784 | 14,280 |

Preparation took 321 s and export took 22.7 s on a shared host. Including indexes, ten plans, 408 road inputs and 845 elevation grids occupied 183.88 MB. The release and code check passed. Whole-file and range hashes matched. As in the earlier pilot, keep this local pending complete input provenance and coverage checks.

Only 18 of 56 requested shield cells were exportable. In an isolated worker the CIP build identity was initially unavailable. Opening one road cell enabled all 18 lookups. With local revisit reads and live builds disabled for the check, six passes over all 18 took 12–22 ms of process CPU each. One live generation took 16.50 CPU s. All 41 candidates and nine empty results matched. This excludes establishing source identities. The drives did not count shield hits separately. Do not extrapolate this saving to the whole drive.

A separate profiled sign worker generated three fixed tiles near 40.71, -74.00 and repeated the first one. Each version used its own road pack and the same 808-grid elevation pack. The candidate read 14 distinct shield records, 129 joined layers and 41 wall records from the pack. It generated junction stations live for the other 28 cells of the first search and none of the next two searches, compared with 42, 36 and 36 live generations in the control. All six output files had identical SHA-256 hashes across versions.

The first sign tile took 123.69 CPU s vs 95.06 in the control. The next two together took 31.41 vs 64.58 CPU s. Repeating the first tile took under 6 ms on both. The sequence totaled 155.11 vs 159.64 CPU s. These single runs include Python profiling and the candidate counted regional reads. They demonstrate reuse and a cold cost, with too little evidence to conclude a speedup.

### Temporary files

With ADAPTIVE and REUSE, jobs requesting road surfaces can compress the private session copy of `.skin.pkl` on generation and restoration. Inputs from 16 KiB through 32 MiB use native Zstandard level 1 only if the result with its header is smaller. The reader accepts the old format, bounds decompression, checks length and CRC and uses the existing restricted loader. Corrupt inputs follow the usual rebuild path. The game files, content hashes and persistent revisit records keep their formats.

In six alternating trials on 36 inputs from the control cache, 4,039,259 bytes became 1,739,923 bytes. Every file decoded to the original bytes. Median Linux process writes fell from 4,104,192 to 1,810,432 bytes (56% less), with 36 writes either way. Median publication CPU rose from 5.5 to 23.3 ms. This measures one private copy on Linux. It does not measure physical SSD wear, and it excludes other road files.

### WorldLab with the same elevation grids

Both series used the drive settings above, a fresh generated cache on the first visit, a server restart for the return, and the earlier 808-grid elevation file. The control ran `9ca2522` with the 179.72 MB pack. The candidate used the new plans and road inputs with the same elevation file for a total of 179.98 MB. The difference also includes 19 more specification records. Installation is excluded from the write counters. An initial trial crossed the 2 GB disk reserve, evicting 2,726 files. We discarded it and restarted from a fresh seed after freeing space.

Each visit used all 16 local LiDAR cells, logged six packed plan hits and ran for about 285 s. None settled. External 3D models were off and the archive lacked some fallback sources. Preparation, tests and other jobs overlapped the runs unevenly on a shared host with a four-core CPU quota. There was one observation per configuration and visit. The server logged one and zero event loop stalls in the controls and five and two in the candidates. These runs expose a regression risk but cannot isolate its cause.

| Visit | Preview s | Grade s | First road s | Terrain ready s | Driving CPU s | Driving MB | Total CPU s | Total MB | Road keys |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Control first | 16.45 | 71.97 | 115.05 | 151.80 | 200.22 | 178.31 | 887.85 | 725.58 | 20 |
| Candidate first | 23.15 | 87.58 | 166.87 | 176.99 | 239.85 | 260.78 | 947.77 | 609.49 | 8 |
| Control return | 6.70 | 18.60 | 9.77 | 127.18 | 143.96 | 95.89 | 673.34 | 283.36 | 36 |
| Candidate return | 17.56 | 37.36 | 21.94 | 146.48 | 223.22 | 85.43 | 982.69 | 345.58 | 31 |

The candidate first visit wrote less overall but delivered only eight of the control's 20 road keys. By the last of those eight deliveries, the control had used 661.35 CPU s and written 624.75 MB in 218.17 s. The candidate used 940.59 CPU s and wrote 608.08 MB in 282.62 s. On return the candidate wrote 10.9% less during motion but 22.0% more overall. At the last of 31 shared keys the control had used 624.57 CPU s and written 279.23 MB in 262.77 s. The candidate used 968.67 CPU s and wrote 341.19 MB in 279.93 s. Other jobs and tiles differed at these points. The initially thinner cache also left more work for the second visit.

The 32 temporary surface inputs in the candidate cache repeated the isolated write reduction (3.68 to 1.61 MB). Median CPU to publish and read that set rose from 84 to 127 ms. Road content dominated the matched road job timings, with placed items and markings particularly expensive. The road surface stage was a small share. Investigate the queue, item generation and markings before enabling this for players.

### Which differences reached WorldLab

Comparing the two first visits, all eight shared road surface descriptions and every height on three common grids matched. The last delivered materials differed at 504,241 samples. Of those, 487,928 were on the candidate block still showing a preview and 16,313 on a block with different photo updates. Neither of the two comparable full photos matched. On return all 31 shared road surfaces, four height grids and four full photos matched. The last materials still differed at 73 samples on the starting block. Both return logs report the 73-sample forecourt correction. The candidate completed it after the next block arrived and did not send that starting block's updated terrain again.

Pairing terrain sent **together with the same JPEG** on the same block gave two matching updates on the first visits and five on return, all with zero material differences. This excludes unmatched updates. Within the candidate series the last materials differed at 504,698 samples between visits, with no common co-delivered photo revision. Within the control series they differed at 1,320 samples. Photo timing still matters.

At 87 s the first-visit terrain renders differed because the candidate was still grading. At 97 s, before motion, all three first-visit terrain views matched pixel for pixel. On return, 1,346 of 360,000 appearance pixels differed at 97 s, with identical heights and normals. At 203 s the two versions matched on all three terrain views for each visit. Full scene appearance still differed at 128,202 pixels on the first visit and 14,913 on return. Comparing the candidate's first and return visits also showed different terrain at 203 s as the blocks arrived at different times.

On the candidate return WorldLab flagged steps at 45 of 504 terrain edge samples, nine road surfaces more than 10 cm below ground and two more than 60 cm above it without a deck. These observations do not establish road accuracy against surveyed data or parity with an online game. Keep this pilot local and experimental. Do not replace the full map service based on these runs.

## Reading prepared road layers and applying photo updates

### Avoiding the second road decode

With `--road-inputs`, the offline preparation tool now saves a small source summary along with eligible joined road layers. It records the raw count, presence of rail, provenance, immutable source stamp and estimated memory footprint. This lets the server determine which tag versions to ask for without first expanding the original BCIP road arrays. The joined layer still uses its normal key, including the server code, lane and rail versions when applicable, OSM version and processing switches. A neighbour change, a local replacement, a missing record or a damaged record takes the ordinary path. Local data takes precedence. The original sources remain necessary. Older packs still work through the ordinary lookup.

Use ADAPTIVE with PLANS for this shortcut. In batch mode the server lets the road request check its prepared layer before fetching the raw section with other layers. With DIRECT and ADAPTIVE the server can also read a local compressed road NPZ without writing a second, uncompressed raw mirror. The joined decode cache is separate. Existing mirrors are still readable. Turning the switches off requires no migration. As with the previous regional pilots, run offline preparation and verification against the same build and settings as the client before installing the files locally. No changes to the public CDN are required.

### Keeping the ground and photo together

A late full photo could reach the client separately before the corrected material masks. In adaptive mode the server waits for the correction callback. If the terrain changes, the terrain refresh already carries the photo. If the masks stay unchanged, the current block gets just the photo. A superseded callback cannot send the old photo over the new one. Corrections still use new filenames and preserve leases on previous files. Gas station paint keeps its exclusion from future lawn corrections even if applying it did not change a sample this time. This addresses update ordering. The renderer can still show a preview while a source is unavailable.

### Regional preparation and isolated CPU test

Rebuilt the earlier Manhattan box with `--road-inputs` and the same extended `--shield-bbox` from a new seed. Generation took 309 s and export 26 s on the test host. These were timed separately from the drives. This is a small pilot with shared neighbouring cells. The times and space do not scale directly with road length.

| File | Contents | Bytes including index |
| --- | --- | ---: |
| Plans | All four requested cells, ten exported in total | 3,509,061 |
| Elevation | 845 lossless grids, including requested coverage at zooms 14 to 16 | 93,895,452 |
| Road inputs | 574 records in 171 cells | 86,508,862 |

The profile check and the file and range hashes passed. The road inputs include 163 joined layers with 163 source summaries, 105 road specifications, 30 ranges, 87 wall sets and route shield data for 26 of the 56 requested cells. The completeness check covers the requested plans and elevation. Optional road inputs still have gaps. The full export was 183,913,375 bytes before the manifest. To hold elevation constant in the drives, the installed files instead used the previous 808 grids, giving 179,980,605 bytes for the control and 180,014,374 bytes for this revision.

The 163 source summaries used 62,352 packed bytes excluding the index. Compared both readers on the **same** new pack with the local joined cache bypassed. The shortcut had to complete without calling the raw array reader. All 195,848 feature rows across those layers matched in geometry, attributes and provenance, with the same memory estimates. Rows can include features from overlapping cells. Four alternating trials per reader in one worker cleared the CIP memory cache between passes. Median process CPU for reading all 163 layers was 5.132 s through the original path and 3.797 s through the shortcut, a 26% reduction. This measures a specific part of the work with local inputs. It excludes fetching the pack and building the resulting meshes.

### Fresh Manhattan comparison

The control was PR revision `00febf0`. Both versions ran the 715 m route at 11 m/s, starting motion 100 s into each offline WorldLab capture, with the same settings as above. The first visit started with the source fixture and preinstalled regional files. The second restarted the server with that version's generated cache. Each used the same 808 elevation grids and the road files prepared for its code. Generation, module tests and rendering were scheduled outside the driving windows. The shared Linux host had a four-core CPU quota. Counters cover the server and its workers. MB are decimal gross writes, including subsequently cancelled writes. Preparation and installation are separate. Each combination ran once.

| Version, visit | Preview s | Graded s | First road s | Terrain ready s | Driving CPU s | Driving MB | Total CPU s | Total MB | Distinct road tiles |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Control, first | 20.09 | 39.51 | 79.98 | 151.64 | 246.45 | 142.97 | 1025.17 | 767.33 | 26 |
| New, first | 12.05 | 41.11 | 71.43 | 138.64 | 244.04 | 155.28 | 1029.47 | 740.20 | 27 |
| Control, return | 11.19 | 21.76 | 13.99 | 133.01 | 215.74 | 133.26 | 882.34 | 327.68 | 53 |
| New, return | 16.88 | 31.59 | 22.44 | 120.86 | 215.96 | 97.96 | 885.04 | 291.34 | 45 |

At 165 s, when motion ended, the new runs had delivered 10 and 22 distinct road tiles against 11 and 42 in the controls. The remainder arrived while stationary. All four captures read 16 LiDAR cells successfully. None settled by the cutoff around 285 s. Both return visits reached 40/40 on the final road progress counter, which measures current demand instead of counting every tile visited. The regional sources still lack some map coverage.

To compare more similar amounts of work, take the nearest process sample to the first delivery of the last road tile shared by a pair. The 24 common first-visit tiles arrived by 277.25 s in the control and 270.50 s here. Cumulative usage fell from 1002.88 to 984.56 CPU s and 763.81 to 725.94 MB. For the 45 shared return tiles the times were 265.39 and 258.39 s, the CPU costs 835.89 and 818.08 s and writes 317.96 and 281.19 MB. This includes other work, including eight extra tiles in the return control over the full capture. The roughly 2% CPU difference at this milestone is small. Full-run CPU increased slightly on both visits.

Before motion, gross writes fell from 489.41 to 455.32 MB cold and from 120.55 to 97.75 MB on return. During motion they rose 8.6% cold and fell 26.5% on return. After motion the return run wrote 95.63 MB, up from 73.88 MB. The local map mirror after two visits fell from 77.26 to 38.16 MB. Linux write calls across the full captures increased from 19,187 to 31,014 cold and from 13,156 to 18,578 on return. Calls include logging and other I/O. They do not measure SSD wear. The new logs include event loop stalls of 2.4 and 2.6 s cold and 3.8 s on return during road warmup, with thread dumps. Neither control logged such a stall. The samples do not establish the cause.

By file hash, 72.85 MB of the 182.00 MB of distinct content sent on return also appeared on the first visit. This includes 18.43 MB of road tile meshes, 17.59 MB of road surface meshes and 16.49 MB of distant textures. Identical content is a candidate for reuse subject to lifetime and slot checks. Logical bytes delivered can already be backed by existing files, so these numbers cannot be counted as additional write savings.

### What matched in WorldLab

Compared the last delivered terrain files on each of four shared 1024 by 1024 grids. A photo-only message can leave an older terrain in this comparison, including for a block the player already left. Also checked the subset with full photos and, separately, the last terrain sent together with each matching JPEG on the same block. The latter omits photo-only updates and can include more than one revision per block.

| Pair | Shared road surfaces | Height differences | Material differences, all grids | Material differences, both full photos available | Material differences, paired identical photos |
| --- | ---: | ---: | ---: | ---: | ---: |
| Control vs new, first | 24 | 0 | 488,293 | 394 on 3 grids | 26 in 2 revisions |
| Control vs new, return | 45 | 0 | 18 | 18 on 4 grids | 55 in 5 revisions |
| Control, first vs return | 26 | 0 | 488,807 | 908 on 3 grids | 26 in 2 revisions |
| New, first vs return | 27 | 0 | 1,320 | 1,320 on 4 grids | 0 in 3 revisions |

All shared road surface descriptions matched. On the control first visit the block at (0, 768) ended with a preview. The new first visit corrected 487,899 samples there when the full photo arrived. That accounts for most of the large cross-version count. Between the new visits 906 samples differed on the starting block with different final photos and 414 on (-128, 512) with the same last JPEG. The latter received its photo separately on the first visit. The zero for paired updates does not establish material parity across the drive.

At 97 s the first-visit terrain views matched across versions. At 203 s the control first visit was still missing the terrain delivery for (0, 896), so even the height render differed despite equal final heights. The return terrain views matched across versions at 87, 97 and 203 s. The new first and return arrival terrain views matched, while their full scenes differed at 60,769 of 360,000 pixels. Buildings and other streamed objects arrived at different times. WorldLab still flagged edge steps over 75 cm at 45 of 504 samples, nine low road surfaces on the new first visit and eleven on return, plus two high surfaces without a deck on each visit. There is no demonstrated improvement in surveyed road accuracy.

The next performance targets are stalls during first-ground scheduling and expensive road item and marking work. Of 29 shared return tiles with detailed timings in both logs, logged content and surface CPU together fell from 251.1 to 217.8 s. On 24 shared cold tiles it rose from 303.2 to 312.3 s. These partial timings exclude other jobs. Keep this experiment opt-in. These offline results do not justify replacing live sources, deploying the pack to the CDN or assuming the same performance in BeamNG.

## Road preparation, shared meshes and texture reuse

### Which waits changed

The event loop used to take the workers' admission lock on each road lookahead. Waiting workers contend for that lock while the first ground is being graded. Lookahead now reads its own anchor's published start time, release marker and immutable set of cells without taking the condition. The filter expires at the same deadline. A concurrent release may defer extra speculative cells to the next pose. Jobs still take the lock for admission and completion. This applies to all first-ground lookahead. A test keeps the condition locked while a second thread requests the filtered cells, then checks expiry and release.

Road tile build time is a separate measurement. A 90-second tile warning includes queue time and may occur while the event loop is responding normally. The measurements below keep those warnings separate from event loop stalls over two seconds.

### What the local cache now shares

Enable both `BNGE_CIP_REUSE=1` and `BNGE_CIP_ADAPTIVE=1` for the following changes.

* A complete, cacheable road or road surface record can keep up to twelve large generated CDAE or DDS files beside the pack. Eligible sizes run from 32 KiB through 32 MiB. The pack contains the names, lengths and SHA-256 digests instead of a second copy of the payloads. Small files, the tile manifest and draping inputs stay in the pack. The local files use numbered names based on the cache key and count against the existing eviction budget. Uncompressed files can take more retained space than their packed form.
* On restore the reader checks every file before exposing the record. A missing, damaged or replaced asset is a miss. Publication checks the staged link against the verified bytes, including if the cache entry changed after lookup. The game keeps ordinary paths and slot leases. Updates replace files atomically, preserving existing links. A private road surface can also supply its immutable, content-named file after any deck adjustment. A volume without links falls back to ordinary writes. No path from a regional download supplies a hard link.
* Old packed records still load. Disabling reuse leaves the reader able to restore new records through ordinary byte writes. Earlier readers look for the named side files, which are absent on numbered records, and rebuild on a miss. No change to the mod, protocol, public CDN or manual cache migration.
* For a repeated terrain texture, a process keeps at most 32 paths and digests. The lookup includes the directory, pixels with ambient occlusion, dimensions, mip sharpening and, when applicable, canopy pixels, scale and fade distances. The staged BC7 file must still match the expected length and digest. Otherwise the encoder runs. Only the DDS timestamp moves. A game-visible source photo must never become newer than its pack. The existing persistent DDS cache and distant texture links remain separate.

In adaptive mode, a request arriving while new ground masks are being computed gets the earlier photo with its terrain. A failed correction restores the previous photo and marks the block for retry. A pending full repaint can coexist with a correction of the still-visible revision. Completion checks the identity of the block and its files before changing them. A new photo can supersede a pending one without exposing the intermediate photo with stale masks.

### Isolated file and texture measurements

On the same Linux machine, replayed 212 actual meshes from 55 tile and surface messages from the previous Manhattan capture. Each pass read the same payloads into a fresh output directory. File reads for comparison and output cleanup fell outside timing. Checked every result against the original bytes. The new path linked 159 files (35,058,779 bytes). Median process counters over ten alternating pairs without other test jobs were as follows.

| Mesh restore and publication | Packed | With sharing |
| --- | ---: | ---: |
| CPU ms | 158.30 | 151.54 |
| Elapsed ms | 159.29 | 152.17 |
| Gross write bytes | 36,433,920 | 1,028,096 |
| Write calls | 212 | 53 |

The earlier six pairs with competing jobs gave 123.64 vs 160.05 CPU ms and a similar write reduction. The CPU result varied considerably. The test isolates publication and excludes generating roads and populating the cache.

A second test kept a 2048-pixel terrain texture, then requested identical pixels under different VFS names. All bytes matched. Four alternating pairs measured 555.30 vs 29.37 median CPU ms, 216.22 vs 29.37 elapsed ms and 5,595,136 vs zero gross write bytes. This measures an exact repeat. A new or changed image still needs an encode and pays for the input hash.

### WorldLab with shared meshes in Lower Manhattan

Used the two earlier captures at `c29d59b` as controls. Repeated the same offline high-resolution LiDAR route once per visit with the new code on the shared four-core Linux host. The first visit started with the local sources and installed pilot, then the server restarted with the generated cache. All four captures prefetched 16 LiDAR tiles. Settings were `--quick --steady --offline --setting maxRamGb=6 --setting viewDistanceKm=3 --drive-at 100 --drive 65 --speed 11 --heading 28 --timeout 360` from 40.7111, -74.0044 with pinning and 3DMR off. Enabled BATCH, PACKS, DIRECT, OUTPUT, REUSE, PLANS, ADAPTIVE and ELEVATION under BNGE_CIP. Each capture stopped at about 285 s before settling. Timings include background work and gaps in offline coverage. No test suites or pack preparation ran during these captures. To preserve disk headroom, some identical blobs from completed captures were hard-linked after byte and digest checks during the return run. The live cache was untouched. No reserve warnings occurred.

Rebuilt the same regional pilot including road inputs and extended shield area. Generation took 334.74 s and export 27.45 s. The release check passed. Ten plans, 845 elevation grids and 567 optional facts occupied 183,867,616 bytes. Facts comprised 163 joined layers, 163 summaries, 31 ranges, 100 road specifications, 87 walls and 23 shield entries. The earlier export contained 574 facts. Each version used its own plans and facts with the same earlier 808-grid elevation file. Installed sizes were 180,014,374 and 179,968,615 bytes respectively. Installation and preparation are excluded from the table. This tests a local subset of the data a CDN could serve. The pilot still needs source fallbacks.

| Visit | Preview s | Graded s | First road s | Terrain ready s | Driving CPU s | Driving MB | Total CPU s | Total MB | Distinct road tiles at stop / end |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous first | 12.05 | 41.11 | 71.43 | 138.64 | 244.04 | 155.28 | 1029.47 | 740.20 | 10 / 27 |
| New first | 16.89 | 48.90 | 89.15 | 153.66 | 249.78 | 150.33 | 1026.13 | 724.73 | 9 / 29 |
| Previous return | 16.88 | 31.59 | 22.44 | 120.86 | 215.96 | 97.96 | 885.04 | 291.34 | 22 / 45 |
| New return | 9.42 | 20.55 | 11.76 | 117.76 | 216.76 | 87.38 | 876.37 | 258.04 | 33 / 48 |

MB are gross process writes including cancelled writes, in decimal units. Write calls including logs fell from 31,014 to 25,009 and from 18,578 to 14,105. Total CPU fell slightly while CPU during motion rose on both visits. First-visit readiness regressed. Return visits delivered more roads earlier. For another comparison, sampled counters nearest the last delivery of a distinct road key common to both versions, including any unrelated work up to that point.

| Shared keys | Time s, previous → new | CPU s | Gross MB |
| --- | ---: | ---: | ---: |
| 26 first | 278.43 → 264.37 | 1010.34 → 969.45 | 737.92 → 714.97 |
| 45 return | 258.39 → 223.12 | 818.08 → 723.79 | 281.19 → 216.60 |

The previous event loop logged two stalls over two seconds on the first visit and one on return. Neither new visit logged one. Cold road tile warnings over 90 s rose from two to three. Two included waits of 72.9 and 92.3 s in the queue. The third spent 45.5 s on items. Across the 26 shared first-visit tiles, item and marking work accounted for 108.2 and 100.5 cumulative wall seconds across workers. Neither return logged a slow tile. End-of-capture road progress changed from 25/40 to 28/40 cold and stayed at 40/40 on return. Progress counts cover a different set than all distinct keys along the route.

At four-second intervals, 78 road and 97 road surface assets were seen with links on the first visit. All 175 inodes were seen linked again on return. A separate digest comparison verified 174 distinct cached mesh payloads (39,151,862 bytes) delivered on both visits. Link samples can include temporary links. The texture replay result above cannot establish how often the new DDS shortcut fired during driving. The retained revisit directory grew from 205.79 to 228.30 MB and blocks from 14.86 to 23.49 MB with more tiles delivered. The raw mirror stayed at 38.16 MB.

### Ground and road comparisons

All four final shared 1024 × 1024 height grids matched in every pairing, excluding the anchor preview. Shared road surface descriptions matched too. These are consistency checks, not independent measurements of geographic accuracy.

* First versus return dropped from 1,320 to 47 differing final material samples out of 4,194,304. All 47 were on the starting block with different final JPEGs, 29 involving asphalt and 18 lawn or dirt. A 47-sample forecourt correction logged at about 193 s after leaving the block did not reach the client. The count alone cannot identify those pixels.
* Across versions, cold visits differed at 1,273 samples, including 414 on the same final JPEG. Return visits matched. For intermediate revisions paired by identical photos, three cold and six return cross-version pairs matched. Comparing visits within each version gave zero differences in three previous pairs and 26 differences across five new pairs. Comparing only the last frame would miss that transient discrepancy.
* Arrival terrain-only views at 203 s matched across all pairs. Between new visits, the early terrain appearance differed at 114,953 pixels (87 vs 97 s), and the arrival full scene differed at 79,462 of 360,000 pixels with objects still streaming. WorldLab still flagged 45 of 504 edge steps and nine then eleven low surfaces plus two high surfaces per visit. These results do not establish visual parity in BeamNG.

### Kansas repeat drive

Ran two offline visits on this build at 38.85, -98.2 using the local Kansas source, road plan and elevation fixture, with the same experiments and `--small --steady --offline --setting viewDistanceKm=3 --drive-at 30 --drive 55 --speed 32 --heading 0 --timeout 105`. The second reused the server cache after a restart. These are two visits on the candidate, without a previous-build control.

| Visit | Preview s | Graded s | First road s | Terrain ready s | Driving CPU s | Driving MB | Total CPU s | Total MB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| First | 5.63 | 13.38 | 14.07 | 36.67 | 147.27 | 198.84 | 271.28 | 329.43 |
| Return | 2.83 | 6.17 | 5.60 | 34.18 | 70.02 | 120.13 | 150.01 | 213.05 |

Both covered 1.76 km, reached 36/36 roads and had no event loop stalls, 90-second tile warnings or disk reserve warnings. The first still had files arriving at 110.7 s. The return settled by 106.7 s. All 93 shared road surface descriptions matched. All seven shared final grids matched for both height and material samples. WorldLab terrain-only appearance, height and normal images at 96 s (800 × 450, top:445 at 38.86585, -98.2) matched pixel for pixel. Both had eight of 504 edge steps over 0.75 m.

## Preparing forecourts and local road tiles

In the adaptive experiment the compact small tier gives the initial pair of normal jobs first use of its two local road workers. Trees or other background jobs arriving first wait up to 0.5 seconds for that first burst. Normal jobs can start immediately. After two normal starts or the deadline, ordinary queue selection resumes, including the vegetation turn and the existing aging of far jobs. The grace period never resets during that pool's lifetime. The other layouts, remote scheduler and worker counts are unchanged.

### Offline preparation

Start with a dedicated, clean pre-generation cache on this machine. Run an offline WorldLab drive or pre-cache the area with the intended sources, terrain settings and generation switches. Include the desired road meshes, gas stations and buildings. Stop the server before exporting. Use a single build and map snapshot and a new output directory. Never use a player's cache or files supplied by others.

```sh
.venv/bin/python tools/prepare_cip_roads.py "$PREBUILD" "$NEW_REGION" --local-reuse
```

* The default output is `bake/cip-forecourts.cipf`. Copy this file alongside the existing plans and elevation packs under the new cache's `bake/`. It contains indexed, losslessly compressed polygon coordinates and station IDs. Only ordinary fuel and charging site paint is included. No meshes, serialized Python objects, heights, bus yards or frontage are in this file. Only use trusted offline builds. The integrity checks do not authenticate a publisher.
* `--local-reuse` additionally produces a **machine-local** `revisit/` directory. Use that directory directly at a new cache root or copy it there before launch. Leave existing revisit folders alone. Never distribute this directory on the CDN. It contains generated game files and platform-specific working data, including the engine's existing private draping inputs. The tool never interprets those inputs. On one volume the verified, immutable meshes can share files with the prebuild. A copy to another disk needs the full space. The tool reloads each exported record and compares every byte. Ordinary local cache eviction still applies.
* Add `--local-photos` with `--local-reuse` to include completed local ground photos and their game textures. This optional step costs extra space. The exporter keeps the original key including paint, season and forecourts, both material bit planes from before JPEG encoding, and any canopy data. It skips expiring records and older photos without the material planes or a separate DDS. It checks the JPEG, DDS length, header and stored DDS digest, then compares every copied blob. The finished texture and the cache's private photo can share storage with the trusted prebuild. The exporter also checks the JPEG digest when present. Only records with that digest qualify for sharing the displayed JPEG. Nothing from this step belongs in the regional data pack.
* Use the same server version and inputs. Enable `BNGE_CIP_ADAPTIVE=1`, `BNGE_CIP_PLANS=1` and `BNGE_CIP_REUSE=1` with the existing local CIP pilot. Local content records retain their full original keys. A skin additionally requires the matching anchor, grade, seat and rendering inputs. The tool skips incomplete or expiring content, rejects mixed content variants per tile and does not copy stale-generation indexes. A missing tile or skin takes the usual build path.
* Before drawing a new block, its terrain worker checks nearby forecourts against the same complete content key the road worker uses. The digest covers the tile ID, key and compressed data. Input size, ring counts, coordinates and location are bounded. Disabled gas stations, stale anchors, incompatible sources and corrupt records leave normal delivery in charge. A first build containing the paint does not mark itself for a second build. Other affected blocks still receive refreshes.
* The local export saves repeated work for an area prepared in advance. A completely new location still pays to solve bridge chains, grade terrain and generate meshes. Include pre-generation and installation costs separately when deciding which regions to prepare. Nothing uploads or downloads these files automatically.

### Fill road plan gaps outside the terrain box

Inspect the WorldLab report for the completed drive. The JSON comparison includes two separate kinds of evidence for each drive.

* `performance[].outside_cip` lists XYZ cells the server logged as outside its CIP archive. Counts include repeated mentions. A fallback can still supply these inputs. Inspect the archive coverage and restore the missing source cells from the pinned build before preparing plans again.
* `performance[].plans.provisional_cells` lists distinct road plans that workers reported as incomplete. The planner reads beyond the road cell, so these keys can differ from the missing inputs. A later retry may have completed the work. Missing logs or traces cannot establish full coverage.

To prepare extra plans, pass the same `--road-cell` arguments to `prepare_cip_region.py`, its optional `--ranges-only` pass and `build_cip_region.py`. Keep the original `--bbox` to preserve the anchor and the requested elevation grids. For example, the Lower Manhattan drive needed `--road-cell 14/4825/6159 --road-cell 14/4825/6160`. Duplicate cells count once. With `--require-complete`, a missing plan for either cell prevents publication of the local bundle. Only the completed, verified packs belong in an incremental update.

### Check a route before installing local roads

Record the first drive and the return in WorldLab with the same build, map snapshot and settings. Stop the prebuild server. Select the union of the roads delivered on both drives with this command.

```sh
.venv/bin/python tools/prepare_cip_roads.py "$PREBUILD" "$NEW_REGION" \
  --local-reuse --local-photos --local-drive "$FIRST" --local-drive "$RETURN"
```

Each `--local-drive` points to a capture directory. The tool reads `messages.jsonl` and checks the geotile content IDs, the placement of each surface and its named mesh digests. Session names, anchor numbers and temporary slot paths can vary. Conflicting versions, unpaired deliveries and missing completed records stop the export before it writes local meshes. Repeat the offline preparation for missing tiles with the original inputs. Export to a new directory once the route is covered. The check covers deliveries in the captures. It cannot detect roads that never arrived or guarantee a cache hit after settings change.

`local_content` counts the selected geotiles. `content` counts all complete geotiles available for the regional forecourt pack. The drive filter only limits private road files. All eligible local photos remain included with `--local-photos`. Use the output directly as a fresh cache root on the same volume to preserve shared files. Keep captures, private photo files and the entire `revisit/` directory off the CDN.

### Reproducing the pilot

Used the earlier 715 m Lower Manhattan route, four-core quota, 6 GB server setting, 3 km view distance, 16 local LiDAR cells and the same 808-grid pilot. Set the same eight experimental switches as for the shared-mesh drive, disable external models and pinning, and use the identical local CIP archive. Run `tools/worldlab capture 40.7111 -74.0044` with `--quick --steady --offline --setting maxRamGb=6 --setting viewDistanceKm=3 --drive-at 100 --drive 65 --speed 11 --heading 28 --timeout 360`, a separate output folder per visit and the intended cache folder. Start with the local fixture and pilot. Export the completed road records, then use a fresh copy of the original fixture with just the pilot and these additional files. Restart with that cache for the return visit. Run WorldLab check, compare and render on the captures. Compare shared final heights and materials separately from arrival times and the full streamed scene.

The scheduling-only preparation pass took 285.1 s of capture time and did not settle. It delivered a first road at 79.69 s, down from 89.15 s on revision `69b43d4`. The first two road jobs each logged 1.0 s of queue time. The third and fourth waited 64.7 and 72.8 s. The previous first four included waits of 72.9 and 92.3 s. The first two item stages still took 34.0 and 37.9 wall seconds. Worker stack samples from a separate profiling run showed bridge and tunnel profiles being solved before placing buildings. The profiling run hit the disk reserve and is excluded from benchmark timings.

The tool extracted 32 complete content records and 32 skins occupying 47,421,048 logical bytes, plus two forecourt outlines in 364 bytes. Extraction and verification took 1.25 s. For the measurement the files were copied to an independent cache in 0.26 s with 48,189,440 gross write bytes. Using that prepared cache, the first four road tiles arrived between 21.27 and 21.54 s. This is a cold start of the prepared region. The export represents part of one drive with the same anchor and settings. Extrapolating its hit rate to every road, release or platform would overstate its coverage.

### Matched routes before adding water instructions

In two 285 s captures on `fd8946e` with the prepared files above, the first visit delivered 48 distinct road tiles and the return 60. The first and return controls on `69b43d4` delivered 29 and 48. None settled. Median road queue time fell from 19.09 to 4.90 s on the first drive and from 9.74 to 2.47 s on return. These estimates subtract worker wall time from elapsed time between submission and completion. Only unambiguous completed jobs with one submission and one result count. They include process launch and exclude unfinished work. The longest measured waits were still 42.96 and 39.73 s.

| First then return | Previous | With prepared roads |
| --- | ---: | ---: |
| Preview s | 16.89 / 9.42 | 19.48 / 9.68 |
| First road s | 89.15 / 11.76 | 21.27 / 12.54 |
| Graded s | 48.90 / 20.55 | 40.70 / 22.34 |
| Terrain ready s | 153.66 / 117.76 | 121.68 / 132.32 |
| Motion CPU s | 249.78 / 216.76 | 240.77 / 216.84 |
| Motion writes MB | 150.33 / 87.38 | 135.09 / 108.75 |
| Full capture CPU s | 1026.13 / 876.37 | 982.52 / 854.76 |
| Full capture writes MB | 724.73 / 258.04 | 731.12 / 273.25 |

At the last common road delivery, first-visit CPU dropped from 1012.50 to 615.07 s and writes from 724.07 to 636.13 MB. Return CPU dropped from 723.79 to 543.28 s and writes rose from 216.60 to 217.91 MB. The complete capture did more work and wrote more on both visits. A plan outside the pilot, 14/4825/6158, still took over a minute on return. It lacked complete inputs during preparation.

The two prepared visits matched on all 4,194,304 shared final height and material samples, all four final photos and all 48 shared road surface descriptions. The previously corrected return visit matched both. The old first drive had 47 differences on the starting block. Comparing revisions that carried the same JPEG also matched on all four shared revisions between the new visits. Full scenes still depend on object arrival order.

## Compact water grids

With adaptive mode and reuse enabled, newly completed wet cells can be kept as `.cips` in the ordinary versioned sea cache. The existing native block codec stores the depth and level bits and outline masks. A bounded Zstandard frame preserves those slots. Each record includes a size and digest bound to the raster format, map release, sea or lake provenance and cell coordinates. Normal cache pruning covers the folder. No-water cells use the existing marker. Incomplete bathymetry and short elevation reads remain ineligible. Older mapped cells still work. The experiment can also read existing NPZ files without generating a second, expanded copy.

For an offline region, add `--water` to the road preparation command after a fresh dedicated run with compact cells. Install `bake/cip-water.cipw` alongside the forecourt file. This optional indexed file contains only verified complete water cells from the current raster version. It leaves out temporary endpoint namespaces. The reader bounds each range and decompression size, checks its digest and validates the native slot index and grid dimensions before use. It reads from the pack directly. Missing, misplaced or damaged data falls back to ordinary local sources. The pack requires a trusted build and matching map and elevation sources. It carries no executable objects. Never distribute the optional local revisit folder with it.

### Storage and decode tradeoff

Isolated one pass over the 37 repeatedly used Manhattan water grids from the first prepared pair. All three planes in every compact record had the same slot index, shape and payload bytes as the mapped grids and their original NPZ files. Expanded copies occupied 179,823,352 bytes in addition to 15,102,339 bytes of NPZ data. Compact records alone occupied 23,182,439 bytes. Encoding the existing slot buffers took 1.34 CPU s. Reading and preparing the grids took 0.76 CPU s from compact records, 2.04 s from NPZ and 0.045 s to open the already resident mappings. Checks of slot bytes were outside timing. Mapped access defers page reads, and compact records need private decoded memory per worker. These are single-pass host measurements. The compact format trades some warm-load CPU and shared memory for lower write volume and avoids extra files.

### Manhattan road and water prebuild

Repeated the Lower Manhattan setup above on `dc39f47`, using the same control captures. Rebuilt compatible road plans and facts with the same map release, archive and settings. The seed drive used `--drive-at 200 --drive 65 --speed 11 --heading 28 --timeout 450`. It ran 385.1 s and wrote 591.55 MB before export. It supplied 52 road records and 52 skins (78.38 MB), two forecourt outlines (364 bytes) and 39 water grids (23.41 MB). Extraction with `--local-reuse --water` took 3.60 s. All 39 packed ranges returned the source bytes. Across 37 grids also in the older fixture, regeneration produced 14 depth samples differing only in the sign of zero. There were no numerical differences in those grids. This run did not use prebuilt ground photos.

| First then return | Previous | Prepared roads and water |
| --- | ---: | ---: |
| First road s | 89.15 / 11.76 | 24.18 / 15.09 |
| Median estimated road queue s | 19.09 / 9.74 | 1.75 / 0.34 |
| Preview s | 16.89 / 9.42 | 21.87 / 11.98 |
| Graded s | 48.90 / 20.55 | 55.61 / 24.67 |
| Terrain ready s | 153.66 / 117.76 | 119.78 / 125.66 |
| Motion CPU s | 249.78 / 216.76 | 241.73 / 213.76 |
| Motion writes MB | 150.33 / 87.38 | 157.03 / 108.25 |
| Full capture CPU s | 1026.13 / 876.37 | 958.18 / 787.07 |
| Full capture writes MB | 724.73 / 258.04 | 514.00 / 263.73 |
| Distinct road tiles | 29 / 48 | 58 / 61 |

Installation of local roads wrote another 80.23 MB. Regional files were already on disk. At delivery of the last shared road, the candidate had written 386.57 and 206.32 MB against 724.07 and 216.60 MB. The return drive settled at 274.4 s and recorded one 2.1 s event loop delay during distant cover preparation. Other drives ran for about 285 s without settling. The candidate visits matched on all four final height and material grids, all four full photos and 58 common road surfaces. Offline source warnings, 45 of 504 ground edge samples over 0.75 m and some road clearance warnings remained on both candidate visits. Agreement measures repeatability, not survey accuracy.

## Reusing source photos on a return drive

With `BNGE_CIP_ADAPTIVE=1` and `BNGE_CIP_REUSE=1`, completed JPEGs paired with verified DDS files can share storage between sessions and the revisit cache. The server checks the JPEG digest on the staged file before decoding and publishing it. A missing digest, disabled reuse or unavailable hard link keeps a private game copy. A mismatched digest causes a cache miss. RGB images skip a redundant conversion. Material classification still uses the decisions recorded before JPEG compression.

Keep shared files immutable. Cache lookups leave source photo timestamps alone, so a frequently used photo can age out ahead of its pack. On a coarse clock or after clock skew, the server backdates a private copy if the DDS would otherwise be as old as the JPEG. Crossing a volume boundary also costs a copy. Unlinking a cache entry leaves live game files intact. An in-place external edit affects all links until the next validation.

To compare CPU and write counters on identical data, run `python tools/benchmark_cip_output.py CACHE --photos --runs 8` on a WorldLab cache. This copies the inputs to a temporary directory, verifies RGB equivalence and checks the published bytes. It includes JPEG decode and publication. It excludes the DDS, other game files and filesystem metadata outside the process counters.

## Reusing finished terrain on a return drive

With both `BNGE_CIP_ADAPTIVE=1` and `BNGE_CIP_REUSE=1`, the server can publish the same terrain file again through a hard link. The existing block cache retains a reference when the game drops a slot. This works across server restarts on the same filesystem. It costs directory entries, reads for verification and space to retain recently used outputs. The block cache budget and pruning still apply. Turning off the block cache disables these links.

* Height PNGs use the exact quantized samples, dimensions and encoder version. Native terrain also keys on the server version, material indices, palette and source IDs. Identical data at a different world height can share file bytes. Each message still carries its own height range and position.
* There are 32 buckets each for terrain and height and 128 each for nonblank masks and distant building meshes. Up to eight files share each bucket within its original single-file byte limit. On a miss, newer files that fit stay linked. Hits leave file timestamps alone apart from filesystem link and access metadata. Concurrent writers can temporarily exceed those limits. Files above 4 MiB for terrain, 3 MiB for heights or 128 KiB for masks bypass retention. Only grids up to 1024 per side qualify for height and terrain reuse. Building files from 32 KiB through 1 MiB must match in full after generation or retrieval from the revisit cache. This also lets a provisional tile avoid a repeat write without treating incomplete data as current.
* Publication checks the linked file's SHA-256 before replacing the game path. A cache miss, damaged file, race or unavailable hard link falls back to the encoder. Keep linked files immutable. An external edit through a hard link also changes other live names of that inode.

A local writer test replayed the distinct height PNGs, nonblank masks and eligible distant building meshes from three successive offline WorldLab drives, in delivery order. Each implementation started empty, retained the cache between visits and verified every published byte. The first return in Lower Manhattan reused 177 of 188 files instead of 86. In Kansas, it reused 42 of 44 instead of 25. Linux process writes for these files fell from 14.71 to 1.00 MB and from 6.41 to 0.025 MB respectively. Both third visits reused every file in this subset. This isolates file publication. It excludes terrain .ter files, distant terrain geometry with session-specific material names, cache metadata and other game files. Whole-drive measurements also depend on which background work finishes.

With adaptive mode, draped sidewalk runs take the bank behind the curb into account when simplifying their profile. The worker samples the drawn terrain for the visible and collision vertices together before clipping to the tile. For steep slabs the existing native subdivision kernel splits edges with more than 0.8 m of height change. In a Lower Manhattan capture, slopes rising 0.86 to 0.99 m left part of a sidewalk below ground even with every corner above it. Checking a smaller terrain footprint exposed that error. The 0.10 m depth and road area thresholds in WorldLab stay unchanged. The worker handles every affected material, including brick. The simpler collision mesh can span a rise between level endpoints. The worker checks its triangle centres in the same terrain query as the vertices. For faces over 8 cm below ground, it also splits long edges at up to 2 m along each horizontal axis using the same native routine. Neighbours share the split edges. For added vertices it interpolates the endpoints’ clearance above the ground, samples the terrain again and keeps matching UVs and materials. Level slabs keep their topology. A different skin key prevents an older sweep from answering this request. This does not change the road plan or elevation data. Check steep slopes, curb collision and ramp transitions in game before wider use.

WorldLab compares block edges at the footprint used for far-tile coverage. The south and west have boundary samples. The north and east require projecting one grid interval. The former six-metre slope estimate could flag continuous curved terrain. The 0.75 m threshold and 1% share remain in place. A passing join check cannot rule out a gap between samples.

## Incremental regional updates

Use two complete, immutable [region builds](../tools/build_cip_region.py) and a new output name. The publisher can provide a single data file per supported base and target pair through the existing distribution channel.

```sh
python tools/cip_update.py build regions/previous regions/current updates/previous-current.cipd
python tools/cip_update.py apply regions/previous updates/previous-current.cipd regions/installed --sha256 "$TRUSTED_UPDATE_SHA256"
```

1. Keep the publisher's JSON output. Authorize its base manifest digest, target manifest digest and update SHA-256 through authenticated release metadata. Offer the full region if the base differs or the delta is larger. Authenticate the expected digest independently of the downloaded file.
2. The update contains the new manifest, changed pack indexes and instructions for complete records in physical order. A record can be literal, a copy by base record number, or a copy with a replacement stamp and digest. Omitted records disappear. The allowed packs are plans, elevation, optional road facts and the optional forecourt and water files described below. Never distribute private revisit files.
3. Apply into a new sibling directory with room for the changed packs. The installer checks the transfer, exact old manifest, every old pack, bounds, and every new pack's length and SHA-256. It publishes by directory rename only after success. Unchanged packs share immutable files where possible. By default, changed packs are assembled in full, even for a header-only change. Keep the old directory for rollback. Select the new region between sessions, with the same profile and freshness checks as a full install.
4. This is offline tooling. It does not fetch updates, switch the running game or change the production CDN. The update format supports manifests and indexes up to 32 MiB, records up to 64 MiB and packs up to 4 GiB. Client-specific reader limits and data licences still apply.

An offline Manhattan build grew the elevation region from 808 to 845 grids. The update transferred 4,372,225 bytes for a 184,339,390-byte bundle, reusing 808 elevation and 362 fact payloads plus the complete plan pack. A rebuild from the previous 845-grid region transferred 255,108 bytes. Both reconstructed every file byte for byte. Applying them took 1.78 and 1.43 CPU seconds respectively and wrote about 181 MB each on Linux, excluding the transfer itself. These measurements cover the same map release. They do not predict how much of a future map release will change.

```sh
python tools/run_tests.py test_cip_update test_terrainlinks test_worldlab test_staging test_terrain_files test_blockcache test_sidewalk_collision
```

### Reusing the manifest and indexes

For small updates, the manifest and pack indexes can dwarf the new data. Publishers can opt into update format 2 after upgrading the installer.

```sh
python tools/cip_update.py build regions/previous regions/current updates/previous-current-v2.cipd --delta-metadata
python tools/cip_update.py apply regions/previous updates/previous-current-v2.cipd regions/installed --compact --sha256 "$TRUSTED_UPDATE_SHA256"
```

The publisher looks for runs of at least 32 matching bytes in the corresponding old manifest or logical pack index. Each instruction gives a literal length, a source offset and a copy length, followed by any new literal bytes. References are restricted to the same verified metadata field. The installer checks bounds and forward progress, reconstructs each field to its exact size, checks the new manifest digest and verifies all resulting packs as usual. The old transfer format remains the default. The new installer reads both. The update version is independent of the region manifest version and of the local `--compact` layout.

With four new Manhattan lane tables and 573 reused road facts, the transfer fell from 175,682 to 13,920 bytes for the same 222,184,457-byte logical region. Both compact installations matched byte for byte. This reduces network traffic. The client still verifies all files and writes the new manifest and changed local overlays.

### Delivering forecourt and water changes

When a new road build invalidates a forecourt key, an older outline cannot answer the first terrain request. The game may need a second base texture when the road arrives. Generate the public extras from a clean, completed, trusted road prebuild with the same source releases, server code and paint settings. Include the resulting directory in the normal region build.

```sh
python tools/prepare_cip_roads.py "$ROAD_PREBUILD" "$EXTRAS" --water
python tools/build_cip_region.py "$RUN" "$RANGES" --output "$NEW_REGION" --release "$RELEASE" --extras "$EXTRAS"
```

For a profiled region, keep the generated `forecourts.json` beside the extras directory’s `bake` subdirectory. This preparation file binds the forecourt pack digest to the road build recorded on its contributing tiles. The region builder rejects a nonempty forecourt pack with a missing or mismatched stamp before publishing the local bundle. Re-export older extras from a matching prebuild. The stamp stays on the preparation machine. The player still checks each tile’s full content key.

Omit `--water` if the prebuild lacks finished sea cells. The region builder includes only `bake/cip-forecourts.cipf` and, when present, `bake/cip-water.cipw` from the extras directory. It checks pack type, physical ranges and file bounds. The prebuild exporter checks individual records and consumers still require matching source keys. Never distribute a local reuse folder or use a player cache as an export source.

A region built with extras uses manifest format 2. Update both publisher and installer before using these manifests. An older installer rejects the format. Use the same update commands for format 1, format 2 or a transition between them. Records in changed companion files can reuse unchanged bodies over the wire. Their readers require ordinary files, so compact installs also materialize changed companions and hard-link unchanged ones where possible. A target with no extras deliberately omits both files. Keep a full release available.

### Compact installs for repeat updates

On a server with regional overlay support, append `--compact` to the apply command. The same authenticated delta works with both installation modes. The publisher can read either a complete full build or a compact installation for either input. It verifies each logical pack against the manifest and streams records directly from the overlay and backing file. This avoids writing a full intermediate region. Keep both inputs immutable during publication.

```sh
python tools/cip_update.py apply regions/previous updates/previous-current.cipd regions/installed \
  --sha256 "$TRUSTED_UPDATE_SHA256" --compact
```

Keep the installed `bake` directory together. A changed pack may contain the target index, a lookup table, replacement headers and new records. Its adjacent `.base` file is a hard link to the immutable full pack. Never edit either file in place. The manifest describes the **logical** pack. The installer reconstructs and checks its complete digest before publication. Individual reads still check their normal source, version and record digests. An older server needs a full installation.

A later update can use this installation directly. Each new pack references at most one full base. Any earlier literals still needed move into the new file. Removing an obsolete installation leaves the active hard links intact. Hard links save writes while retaining the old base's disk space, including obsolete records. The installer chooses a full pack if links fail, the table would exceed 200,000 entries, or it cannot establish savings of half the base after table costs within its lookahead (8 MiB of literals plus one record). Reserve space for a full install. To consolidate on the next update, omit `--compact`.

### Filling gaps in preview road ranges

A complete road plan does not guarantee that the initial terrain preview can reuse every grade separation. The planner can consult a neighbour while its inputs are still being prepared. After the first preparation, use the same populated seed and settings in a fresh process. Pass both run directories to the exporter.

```sh
.venv/bin/python tools/prepare_cip_region.py --cache "$SEED" --archive "$ARCHIVE" \
  --build 201352aeb0de6437 --map-release 2026-12-16.0 --release 0.0.13 \
  --bbox "$BOX" --ranges-only >ranges.json
RANGES=$(.venv/bin/python -c 'import json; print(json.load(open("ranges.json"))["run"])')
.venv/bin/python tools/build_cip_region.py "$RUN" "$RANGES" --output "$NEW_REGION" \
  --release 0.0.13 --bbox "$BOX" --ground-filter 1 \
  --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 --require-complete
```

Inspect `missing` and `errors` in ranges.json separately from grid and plan coverage. Only ordinary persistent results from the requested cells can enter the second run. An empty cell can have no ranges. A cell relying on temporary data must still take the normal retry path. The exporter rejects conflicting results under the same key.

### Keeping travel sign inputs in a clipped download

The travel board worker reads a road cell and its eight neighbours. Its ordinary road specifications and grade separations can be prepared ahead of time. Placement still uses the live route memberships, boundaries and terrain. The regional pack adds no rendered signs or separate client cache. This pass is optional. First check how much the full run already contains.

Use the populated preparation cache and the same releases as the full run. The separate process asks for plain road specifications and level ranges over the box plus one ring. The limit of 4,096 cells includes neighbours. Check both `missing_specs` and `missing` (ranges), along with `errors`. A missing input still takes the normal runtime path. Only clean results admitted by the existing road producers can be exported.

```sh
.venv/bin/python tools/prepare_cip_region.py --cache "$SEED" --archive "$ARCHIVE" \
  --build 201352aeb0de6437 --map-release 2026-12-16.0 --release 0.0.13 \
  --bbox "$BOX" --sign-inputs-only >signs.json
SIGNS=$(.venv/bin/python -c 'import json; print(json.load(open("signs.json"))["run"])')
.venv/bin/python tools/build_cip_region.py "$RUN" --output "$NEW_REGION" \
  --release 0.0.13 --bbox "$BOX" --road-input-bbox "$BOX" --sign-input-run "$SIGNS" \
  --ground-filter 1 --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 --require-complete
```

Use `--sign-input-run` only for a clipped export. The limit for this run is one cell beyond `--road-input-bbox`, including corners. Choose that box to include the road cells served along the drive. Other facts retain their original bounds. The option accepts only specifications and ranges at the road zoom from a matching preparation profile. It contributes no plans or elevation tiles. The manifest records `input_bounds.sign_neighbour_rings`. Plan and grid coverage checks remain independent of sign input coverage.

For an unclipped export, supply the sign run as an ordinary additional run if needed. The exporter keeps one copy of identical records and rejects conflicts. In a four-cell Lower Manhattan pilot, the full run already included all 32 sign inputs. Clipping road facts to the four cells retained eight. Restoring the other 24 increased the fact pack from 233,776 to 364,594 bytes. The incremental update with `--delta-metadata` was 134,888 bytes. The compact installer linked both unchanged packs and wrote a 135,444-byte facts overlay plus the manifest. These sizes depend on the preparation profile and input coverage.

### Preparing provisional lane counts

In a separate offline pass, compute both the ordinary and ramp lane counts used by the provisional terrain worker. Use the same pinned releases, road coverage and populated preparation cache as the other passes. Add the resulting directory to the regional export. Include any extra `--road-cell` arguments on all passes.

```sh
.venv/bin/python tools/prepare_cip_region.py --cache "$SEED" --archive "$ARCHIVE" \
  --build 201352aeb0de6437 --map-release 2026-12-16.0 --release 0.0.13 \
  --bbox "$BOX" --lane-flow-only >flow.json
FLOW=$(.venv/bin/python -c 'import json; print(json.load(open("flow.json"))["run"])')
.venv/bin/python tools/build_cip_region.py "$RUN" "$RANGES" "$FLOW" --output "$NEW_REGION" \
  --release 0.0.13 --bbox "$BOX" --ground-filter 1 \
  --elevation-zoom 14 --elevation-zoom 15 --elevation-zoom 16 --require-complete
```

Inspect `missing`, `errors` and `facts` in flow.json. A first pass can populate source headers. Retry missing cells in a fresh process after those inputs are available. Optional counts require a clean road layer, three complete rings of neighbouring cells and the context for any additional lane sections. The pass rejects unpinned road files. If a surrounding cell needs a corrected road layer, an operator can explicitly pin the SHA-256 of the verified public source file with `--lane-repair Z/X/Y=SHA256`. A matching file must also be present locally at use time. The centre cell must come from the CIP build. Never pin private data. The table contains the pin, no file contents.

With `BNGE_CIP_ADAPTIVE=1` and `BNGE_CIP_PLANS=1`, the provisional worker checks source stamps already available on disk, the build, join and rule versions, feature order and any pinned hashes. A missing or different input, short read, old pack or disabled cell cache leaves the live solver in place. A cold start may lack the source headers. The worker does not fetch neighbours to validate a table. It uses the matching counts only on the current decoded layer. Road classification, flattening and final grading still use the normal code.

For the four Manhattan cells around spawn, 10,433 features took 10,813 bytes including dependency lists and checksums. Each feature uses one byte for the two lane counts. The four records occupied 987 bytes in a standalone compressed pack. Preparation took about 15 seconds with populated inputs. Both sets of counts matched direct solves for every feature.

In six alternating worker runs on those four cells, median CPU time for reading the layers and obtaining both sets of counts fell from 2.69 to 1.37 seconds. Median elapsed time fell from 2.44 to 1.40 seconds. For three Kansas cells with 44 features the CPU difference was small, 1.24 vs 1.18 seconds. All six outputs on each route matched. These measurements use local inputs and exclude full scene generation. In two Manhattan WorldLab returns the first block's road stage fell from 8.07 and 7.59 seconds to 1.48 and 2.08 seconds, while total CPU rose from 1,002 to 1,162 seconds. Whole-drive costs include signs, distant scenery and variable settling time. Treat these tables as an optional pilot.

```sh
.venv/bin/python tools/run_tests.py test_cipflow test_cip_update test_cipplans test_l0roads test_worldlab
```

## Road plans outside the driving path

With both `BNGE_CIP_ADAPTIVE=1` and `BNGE_CIP_PLANS=1`, the speculative plan queue uses the two-kilometre radius around the car. The native planner still collects the physics block footprints along the predicted path, followed by the surrounding square. The server keeps every path cell, every listed bridge priority and every surrounding cell whose nearest edge or corner reaches the radius, using the same local latitude and longitude scales as the square. LiDAR prefetch still gets the original list. Direct requests, source validation, rendering distances and cache formats are unchanged.

In Lower Manhattan a corner of the square reached 14/4825/6158. The recorded drive never needed a road plan there. Preparing it in the background cost 59.29 CPU seconds on the first visit and 49.99 on return. It was provisional both times. With the radius check the two drives skipped that work, and all 16 LiDAR cells still loaded. Steering toward the cell can bring it back into the queue. This change cannot make a missing source complete. A sudden turn toward a corner can leave less preparation time.

To check a new route, compare WorldLab job traces for completed plan events, provisional source warnings, the first road and terrain times, and the number of delivered tiles. A shorter queue alone does not establish equivalent coverage. Compare final terrain heights, material indices, photos and shared road surfaces as well.

## Cached photos on the first terrain block

With `BNGE_CIP_ADAPTIVE=1`, a low-speed CIP start in detail mode checks whether the local store has the first block’s full photo. The photo job still verifies its inputs and runs alongside the provisional height worker. A hit gives it until the heights arrive before scheduling a stand-in. A pending photo still gets a preview with the usual bounded wait. A cold start keeps its early preview, including when `BNGE_CIP_DEFER_PHOTO=1` delays painting the full photo.

With `BNGE_CIP_OUTPUT=1` as well, the worker can send back up to 3 MiB of height and layer arrays for an eligible first block. A ready photo classifies the samples before the first terrain write. If a ground stand-in or cutbank needs the file sooner, the server publishes it first. The preview, graded terrain and live refresh paths keep their existing material and snow rules. No new persistent file or CDN format is needed.

For a repeat test, compare the `anchor_ready` terrain, masks and ground photo by digest as well as the later graded blocks. Compare process writes before motion and while driving separately. The first block can save a preview JPEG and its packed DDS even when later speculation varies enough to obscure that change in a whole-drive total.

### Retry delay for distant scenery

When a distant bridge or building tile fails because no elevation source could provide its data, the small machine's road worker can spend most of the next minute rebuilding the same tile. With `BNGE_CIP_ADAPTIVE=1`, the server waits 1, 2, 4 and 8 seconds, then up to 10 seconds between attempts after repeated `DemUnavailable` errors. The tracker keeps the tile pending. The key includes the anchor, scenery type, coordinates and elevation zoom. Success clears the delay. A new failure more than 30 seconds after the previous deadline starts at one second again. The table holds at most 256 entries.

The delay applies only to distant scenery. It leaves ordinary missing cells, near roads, collisions and terrain requests alone. A missing source can still leave a gap in the background until it recovers. The next retry may lag that recovery by up to 10 seconds, plus any queue time. No placeholder elevation enters the cache.

### Checking repeat drives in WorldLab

For a restart with the same game profile path, use [`--repeat-profile`](WORLDLAB.md#testing-repeat-visits) on the first and subsequent captures. Changing the profile path changes the terrain cache keys. The default WorldLab capture still starts under a random path.

With `BNGE_CIP_ADAPTIVE=1` and `BNGE_CIP_REUSE=1`, recent terrain files can use two alternate buckets if their first choice is occupied. Two 1024-square files would exceed one bucket's 4 MiB limit. The pool still has 32 buckets and uses the same block cache budget. A hit checks the linked file before publishing it. Photo and snow revisions use the complete corrected terrain bytes and encoded mask bytes for reuse. A change to the heights or material listing prevents a match even when the photo is the same.

Use `python tools/worldlab check CAPTURE --only log` on each visit. WorldLab reports disk reserve cutbacks and long road waits separately from the common warnings. It counts the road tracker's warning once even when the server also prints several stack dumps. Ordinary cache eviction at the size cap can occur without a reserve warning.

If the disk crosses the reserve, the cache can evict source files that an offline replay cannot download again. Keep that run as a low-space test. For the usual comparison, free space elsewhere, restore the same input set and restart the series from the first visit. Include room for WorldLab's own capture files on the same drive.

For render comparisons, use `render --require-visible` with a camera at the actual route endpoint. Check the terrain alone as well as the whole scene. A pass verifies that the camera saw geometry. Compare the shared terrain samples, material indices and road surfaces separately.

### Limiting startup writes on repeat visits

The server normally merges three or more idle revisit packs below 8 MiB. That can copy tens of megabytes before a car moves, even when all the records are current. With `BNGE_CIP_ADAPTIVE=1`, the startup prune first applies the usual size limit and saved-area protection. It then considers leaving up to 16 of the largest small packs in place, starting at 256 KiB including their indexes. A pack qualifies when all its entries survive, each key occurs once in that pack and none of its keys overlap a pack outside the merge. Older copies in other merge candidates still drop out.

Keeping more files costs directory lookups and up to two open handles per retained pack per reader. At 64 packs in the directory the usual merge runs. When copying out repeated entries from a single pack, adaptive mode takes the newest readable copy that passes the stored length and CRC checks. The disk reserve, record format and on-read checks are unchanged.
