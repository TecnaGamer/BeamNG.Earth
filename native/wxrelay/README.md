# wxrelay

Offline replay for BeamNG.Earth radar r1. The crate header in [src/lib.rs](src/lib.rs) lists the Rust entry points.

```sh
wxrelay replay <recording-dir> <output-dir> --unsigned
```

Place original MRMS `.grib2.gz` recordings for one domain directly in the input directory. The default domain is
`conus`. Use `--domain alaska|hawaii|carib|guam` for another domain. Set `BNGE_RADAR_URL` to the output directory.
Each invocation publishes a fresh `radar/` tree containing immutable frames, a latest index, sources, and attribution.
The index uses the end of the newest recorded bucket as its clock.

Unsigned replay uses zero signatures. The conformance test uses the same replay writer with an Ed25519 key generated
in memory for the test. A reader needs the corresponding test public key to verify those envelopes.

The optional NOAA test uses `WXRELAY_FIXTURES` or the sibling S2 fixture directory. Run the tests with `--nocapture`
to show missing fixture paths and reference counts. To regenerate the packed-sample SHA-256 and count reference, run
`python native/wxrelay/tests/reference.py <scratch-dir>` against the inflated copies with Pillow and NumPy installed.
