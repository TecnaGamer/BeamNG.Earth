# wxrelay

Offline replay for BeamNG.Earth radar r1. The crate header in [src/lib.rs](src/lib.rs) lists the Rust entry points.

```sh
wxrelay replay <recording-dir> <output-dir> --unsigned
wxrelay keygen <seed-file>
wxrelay replay <recording-dir> <output-dir> --seed-file <seed-file>
```

Place original MRMS `.grib2.gz` recordings directly in the input directory. Replay checks every grid against the
selected `--domain`, which defaults to `conus`. CONUS is the fixture-verified domain supported by this build.
Set `BNGE_RADAR_URL` to the output directory.
Each invocation publishes a fresh `radar/` tree containing immutable frames, a latest index, sources, and attribution.
The index uses the end of the newest recorded bucket as its clock.

Choose exactly one signing mode. `--unsigned` writes zero signatures. `--seed-file` requires a regular file with a
32-byte Ed25519 seed and verifies each signature against the derived public key. `keygen` creates a new seed file,
with mode `0600` on Unix, and prints the public key in hex. Seed permissions must be owner-only on Unix. On Windows,
use a directory with an owner-only ACL because the seed file inherits access permissions from the directory.

The real NOAA test uses `WXRELAY_FIXTURES` or the sibling S2 fixture directory. These fixtures are available locally.
CI exercises the synthetic replay and whole-tree SHA-256 manifest. Run with `--nocapture` to show NOAA fixture
coverage. To verify packed-sample SHA-256 and counts independently, run `python native/wxrelay/tests/reference.py
<scratch-dir>` on inflated copies with Pillow and NumPy installed. To time single-thread frame encoding with the
local CONUS fixture, run the release tests with `measure_conus_frame_encoding -- --ignored --nocapture`.
