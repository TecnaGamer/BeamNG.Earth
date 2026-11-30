# dempack

Dempack builds the D2 z0–12 elevation release from pinned local files. It reads
tiled TIFF and BigTIFF blocks and PMTiles v3 ranges as needed. It uses a bounded
raster block cache and writes one BNGP pack at a time. The destination's parent
must exist and the release directory must be new. A completed release has a
`manifest.json` written after the tile packs and indexes.

```sh
cargo run --release --locked --manifest-path native/dempack/Cargo.toml -- \
    build inputs.json /staging/dem/base/release-id
```

## Input configuration

Set `release` to the destination's release ID and `builder_commit` to the Git
commit used to build it. All input paths can be absolute or relative to the
configuration file. Keep the input files immutable for the duration of the
build. Supply an exact lowercase file MD5 for each input.

| Configuration key | Local input |
| --- | --- |
| `gedtm30` | GEDTM30 v1.2 float32 COG. Supply its ETag and use `"version": "1.2"`. |
| `mapterhorn` | Pinned Mapterhorn `planet.pmtiles` with 512 px lossless Terrarium WebP tiles. Supply its ETag and release version. |
| `coverage_index` | The corresponding `coverage-index.pmtiles`. Use the pinned Mapterhorn release as its version. |
| `elevation_sources` | The registry JSON array with an `id` and explicit `type` for each listed source. Use the pinned Mapterhorn release as its version. |
| `worldcover` | Array of WorldCover 10 m class COGs. Give each COG a distinct source ID and use `"version": "2021-v200"`. |
| `glo_reference` | Pinned, independently prepared GLO-30 z12 Terrarium WebP PMTiles reference on the same grid, sampled with Mapterhorn's cubic-spline rule. The builder compares it to the raw planet tiles as a coverage check. |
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

Use the local GeoPackage from the source tarball or pass the tarball itself to
the exporter. The exporter copies geometry bytes and records the GeoPackage
checksum. Dempack interprets the geometry and rasterizes it.

```sh
python3 tools/export_dempack_coverage.py source.tar source.dpc
```

Each entry under `polygons` uses the following shape. `tarball_md5` is the
published checksum of the original source tarball and `export_md5` is the
checksum of the resulting DPC1 file.

```json
{
  "id": "source-id-from-the-registry",
  "version": "<pinned source version>",
  "tarball_md5": "<source tarball MD5>",
  "path": "inputs/source.dpc",
  "export_md5": "<DPC1 file MD5>"
}
```

## Release layout

- `{z}/{px}/{py}.bngp` holds Terrarium elevation tiles in the existing BNGP v1
  format with `k = min(3, z)`. `index.bin` uses the existing BNGI v1 format.
- `class12.bin` is a single Zstandard frame. Each decompressed byte contains
  four row-major z12 classes, least significant pair first. Values are 0 for
  sea or absent, 1 for G, 2 for D, and 3 for P.
- `mask/12/{px}/{py}.bngp` holds P tile weights as lossless WebP with the
  same 8-bit weight in each RGB channel. Class12 identifies the mask tiles.
- `manifest.json` records input identities, recipe constants, output file
  checksums, source validation counts and the worst feather seams. Compare
  the p95 seam statistics with the design's 2% target before publication.

Run the synthetic tests with `cargo test --release --offline --locked --manifest-path native/dempack/Cargo.toml`.
