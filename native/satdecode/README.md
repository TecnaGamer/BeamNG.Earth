# satdecode

Relay-side decoding for geostationary cloud products. Give `Hdf5::open` a
`RangeReader` that identifies one immutable object, supplies its exact byte
length and fills the requested buffer. A byte slice works for local files
already in memory. `Hdf5::variable` opens a root-level cloud variable by name.
`Variable::read_region(rows, cols)` returns tightly packed little-endian
samples in row-major order. Keep the open variable to reuse its index for
several regions.

## Accepted HDF5 subset

- Signature at byte zero, 8-byte addresses and lengths, zero base address and
  a finalized superblock v0 through v3. Root names come from compact hard
  links or the legacy type-0 B-tree, symbol node and local heap.
- Object headers v1 and v2 with bounded continuations. Version 3 refers to
  the **layout message**. Lookup3 is verified on modern metadata blocks.
  Numeric scalar attributes can be read inline. The decoder skips the
  contents of ancillary attributes such as `DIMENSION_LIST`.
- Rank-2 arrays use the v3 chunk layout, a v1 type-1 B-tree and little-endian
  1-, 2- or 4-byte integers or binary32. The required filter order is shuffle
  then zlib deflate. The chunk filter mask must be zero. Each range must
  contain one complete zlib member with its Adler-32 trailer and exactly the
  expected expanded size. Edge chunks contain full chunk extents.
- The only contiguous data access is a v3 rank-1 signed i16 `x` or `y` axis
  with inline binary32 or binary64 `scale_factor` and `add_offset`.
- The reader rejects unknown layouts, dense and external links, shared
  messages, dense attributes, unsupported datatypes and filters, and
  out-of-bounds ranges. A requested unallocated chunk returns
  `MissingChunk`. The caller applies each product's missing-value rules.

Limits are 1 GiB per object, 8,192 samples per dimension, 256 root links,
64 KiB for the local name heap, and 1 MiB, 32 blocks and 4,096 messages per
object header. Tree limits are 512 nodes, level eight and 8,192 possible
chunks per variable. A chunk can expand to at most 256 KiB and a read can
return at most 128 MiB. The compressed chunk cap is
`raw + floor(raw/256) + 64`. The decoder reads the bounded index once
and fetches only the payloads of chunks intersecting a requested region.

## Navigation and CLD1

`Geostationary` maps geodetic µdeg to scan picoradians and back over an
oblate ellipsoid. It uses GOES sweep X and AHI sweep Y, with east-positive
scan x and north-positive scan y. `GeoGrid::goes_from_file` uses the actual
packed axis values and attributes for each file. The GOES full-disk probe's
quoted 0.000280 rad step spans the disk at 10 km, while its 5,424-column
2 km grid implies about 0.000056 rad. Deriving the step from metadata covers
both without a resolution-based assumption. The nominal Himawari-9 2 km
preset uses the AHI scan factors and offset recorded in the code.
`GeoGrid::new` accepts explicitly supplied axes.

Distances are normalized by the ellipsoid's equatorial radius and calculated
with signed i128 Q50. Sine and cosine use quadrant reduction and 13 Taylor
terms. Atan uses reciprocal and π/4 angle reduction and 24 alternating terms.
Square root uses integer floor square root. Fixed-point products and quotients
truncate toward zero. Conversion to public units rounds nearest with ties
away from zero, and scan-pixel ties go to the greater index. IEEE coordinate
attributes are converted from their bit fields using integer operations.
These rules fix each intermediate value across architectures independently of
endianness, floating-point mode, FMA or libm. The limb is decided by the
ellipsoid visibility or ray discriminant in the same fixed-point arithmetic.
The inverse becomes sensitive to scan-angle quantization at that boundary.

For area counts, map each source pixel center with `GeoGrid::pixel_to_cld1`
and accumulate valid mask samples in `MaskCount` per cell. Clear and probably
clear receive zero weight, probably cloudy half, and cloudy full. Fill is
excluded from the count. `GeoGrid::cld1_to_pixel` provides the nearest source
pixel for a CLD1 cell center. Longitude wraps in the canonical CLD1 lattice.
`Uncorrected` passes the surface intersection through the height-aware
`Parallax` hook while the correction is pending.

`cloud` also converts measured CCLF fractions and ACHAF/CHGT top heights.
`CloudFields` packs a CLD1 pixel using `wxsky_frames`. Phase interpretation,
layer reduction and quality assignment are supplied by the caller. Projection
and aggregation run on the relay before publication of integer frames.
