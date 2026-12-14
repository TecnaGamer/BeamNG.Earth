# dempack

Dempack builds the D2 z0–12 elevation release from pinned local files. It reads
tiled TIFF and BigTIFF blocks and PMTiles v3 ranges as needed. Workers use
separate caches, and a single writer publishes each zoom's packs in Hilbert
order. Release bytes are independent of the worker count. The builder
supports Linux and macOS only.

```sh
cargo run --release --offline --locked --manifest-path native/dempack/Cargo.toml -- \
    build inputs.json /staging/dem/base/release-id --threads 4
```

The default uses up to four available workers. Plan for about 2.5 GB of memory
at four threads, with up to 512 MiB of raster blocks per active z12 worker.
The output's parent must exist and its final component must match `release`.
Start with an empty or absent release
directory. To resume an interrupted build, rerun with the same inputs,
builder sources and release directory. The worker count may change.
`progress.json` pins the build identity, and the per-pack records under
`.progress/` let the builder reuse packs whose files still match their
checksums. An unreadable JSON pack record triggers a rebuild of that pack. A
malformed `progress.json` triggers a full rebuild of the generated release files.
The builder holds a lock on the output directory while writing. It stages
temporary files under `.progress/` and removes them after publishing
`manifest.json`.

## Input configuration

Set `release` to the destination's release ID and `builder_commit` to the Git
HEAD used to compile the builder. Set `builder_dirty` to match the compiled
status of tracked files in `native/dempack` and `native/earthfast/src/dsm_kernel.rs`.
It defaults to `false`. The binary checks both values and
records a digest of its sources in the manifest and progress marker. All input
paths can be absolute or relative to the configuration file. Keep inputs
immutable during the build and supply their exact lowercase file MD5s.

| Configuration key | Local input |
| --- | --- |
| `gedtm30` | GEDTM30 v1.2 float32 COG. Supply its ETag and use `"version": "1.2"`. |
| `mapterhorn` | Pinned Mapterhorn `planet.pmtiles` with 512 px lossless Terrarium WebP tiles. Supply its ETag and release version. |
| `coverage_index` | The corresponding `coverage-index.pmtiles`. Use the pinned Mapterhorn release as its version. |
| `elevation_sources` | The registry JSON array with an `id` and explicit `type` for each listed source. Use the pinned Mapterhorn release as its version. |
| `worldcover` | Array of WorldCover 10 m class COGs. Give each COG a distinct source ID and use `"version": "2021-v200"`. |
| `worldcover_expected_tiles` | Required, nonempty array of tile IDs from the pinned WorldCover inventory. Use the same IDs as in `worldcover`, for example `N00E000`. |
| `worldcover_ocean_only_tiles` | Optional array of IDs from the expected list that may omit their COG because they cover only ocean. |
| `glo_reference` | Pinned, independently prepared GLO-30 z12 Terrarium WebP PMTiles reference on the same grid, sampled with Mapterhorn's cubic-spline rule. Used to check the raw planet tiles. |
| `polygons` | Array of exported GeoPackages, one per national DTM listed in the coverage index. |

Each input uses the shape below, with its own ID, version, path and MD5. The
`etag` field is required for GEDTM30 and the Mapterhorn planet and optional for
the other files.

```json
{
  "id": "gedtm30",
  "version": "1.2",
  "path": "inputs/gedtm30.tif",
  "md5": "<file MD5>",
  "etag": "<source ETag>"
}
```

Take the expected WorldCover IDs from the pinned inventory, including IDs
whose COGs are missing locally. The builder rejects unexpected COG IDs and
requires a COG for each expected ID outside the ocean-only list.

Pass the local source tarball and its pinned MD5 to the exporter. The exporter
hashes the entire tarball as it streams and verifies the hash before opening
its GeoPackage. It stages the extracted GeoPackage next to the output and
limits the member to 1 GiB. The DPC2 header includes both checksums. Dempack
verifies the tarball binding and rasterizes the exported geometry.

```sh
python3 tools/export_dempack_coverage.py source.tar source.dpc --tarball-md5 "$TARBALL_MD5"
```

Each entry under `polygons` uses the following shape. `tarball_md5` is the
published checksum of the original source tarball and `export_md5` is the
checksum of the resulting DPC2 file. Regenerate existing DPC1 exports from
their source tarballs.

```json
{
  "id": "source-id-from-the-registry",
  "version": "<pinned source version>",
  "tarball_md5": "<source tarball MD5>",
  "path": "inputs/source.dpc",
  "export_md5": "<DPC2 file MD5>"
}
```

## Terrain and verification

Set the required `open_ground` field to `true` to enable the open-ground blend
or `false` to disable it. The open-ground rule uses the same 400 m WorldCover
box as the built-up gate. It applies smoothstep over 0.50–0.80 open share and
suppresses the weight as tree plus built-up share rises over 0.02–0.10. The builder applies the
quantized weight after the built-up gate and before the DTM feather. It uses
raw Mapterhorn GLO on land outside the DTM core with a feather weight below
255, a valid GEDTM30 sample, and GLO-30 as the only DSM or mixed source in the
coverage index. This includes the DTM feather band. The open-ground weight
tapers to zero over 150 m toward ineligible tiles, using centre-to-centre
distances and smoothstep before rounding to a byte.

Run the GLO-30 consistency check as a standalone pre-pass to get a JSON report
without opening the terrain COGs or writing to a release directory.

```sh
cargo run --release --offline --locked --manifest-path native/dempack/Cargo.toml -- \
    validate-glo inputs.json --skipped-output skipped_non_glo_tiles.json
```

The check counts skipped land-bearing tiles that list another DSM or mixed
source. The optional `--skipped-output` writes up to 1,024 skipped coordinates
in Hilbert order. It judges the GLO comparison where at least 1,000 non-sea
pixels with zero feather weight can be compared, and also checks the covered
DTM samples by source. A build aggregates failures across all z12 packs before
returning an error. A failed check leaves the progress records in place.

## Release layout

- `{z}/{px}/{py}.bngp` holds Terrarium elevation tiles in the existing BNGP v1
  format with `k = min(3, z)`. `index.bin` uses the existing BNGI v1 format.
- `class12.bin` is a single Zstandard frame. Each decompressed byte contains
  four row-major z12 classes, least significant pair first. Values are 0 for
  sea or absent, 1 for G, 2 for D, and 3 for P.
- `mask/12/{px}/{py}.bngp` holds P tile weights as lossless WebP with the
  same 8-bit weight in each RGB channel. Class12 identifies the mask tiles.
  Dempack uses that byte divided by 255 for the z12 feather. Exact sea stays
  zero. Land that would round to zero keeps the sign of the blended height
  with one Terrarium tick, with a positive tick for an exact zero. The
  `TERRARIUM_ZERO` sea sentinel applies only at z12. At z0–11 the same tick in a
  stored tile can be an exact zero elevation from averaging.
- `skipped_non_glo_tiles.json` lists up to 1,024 skipped z12 coordinates
  as `[x, y]` pairs in Hilbert order and flags truncation. The manifest records
  the full count.
- `manifest.json` records input identities, recipe constants, output file
  checksums, source validation counts, coastal fallback pixels and the worst
  feather seams. GEDTM30 renormalizes bilinear weights when at least two
  distinct valid source cells contribute. The coastal count covers z12 sea
  pixels that require Mapterhorn fallback in sampled land-bearing tiles.
  Compare the p95 seam statistics with the design's 2% target before
  publication.

Run the synthetic tests with `cargo test --release --offline --locked --manifest-path native/dempack/Cargo.toml`.
