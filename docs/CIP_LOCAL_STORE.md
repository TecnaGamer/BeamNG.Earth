# Local CIP storage and grouped decoding

Three experiments for servers already using compact cells. All default off. Restart the server after changing its environment.

* `BNGE_CIP_BATCH=1` groups up to four requested map layers per native decode. It also reads LiDAR road heights and the corresponding gaps together.
* `BNGE_CIP_PACKS=1` stores small cells arriving in one range in immutable local packs. Existing loose files remain usable. Reverting to loose-only mode leaves packs on disk and may download their contents again. Use separate cache roots for comparisons.
* `BNGE_CIP_DIRECT=1` reads LiDAR road heights directly and limits duplicate local files during normal driving. See [the driving experiment](#driving-and-direct-reads) below.

The regular CIP switch, release, code-input checks, weekly data pins, coverage and fallbacks still apply. No new CDN format, kernel export, terrain key or game setting is needed. The switches are excluded from block cache settings because none changes a generated block. There is no migration or destructive rewrite of an existing cache.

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
