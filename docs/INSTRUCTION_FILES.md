# Buildings from open3dEarth instruction files (experiment)

**Off by default. Not yet checked in a game, and not yet tried with a real site's files.** So far it was only tested with a
small made-up site in the server's tests.

[open3dEarth](https://github.com/TecnaGamer/open3dEarth) describes a place in *instruction files*: small files that say
how each building is built up (walls, storeys, windows, doors, roof) instead of storing a finished model. BeamNG.Earth's
world server can read such a folder directly and draw those buildings. The instruction files are the only source: nothing
is converted, exported or downloaded.

## Try it

You need a folder with a site in it. BeamNG.Earth does not contain one and does not download one. You also need the
native library, which is not in the release yet, so for now this is for people who run the server from a checkout.

1. Build the library once. This needs [Rust](https://rustup.rs) and the server's own Python (`.venv`, see
   [CONTRIBUTING.md](../CONTRIBUTING.md#development-setup)); cargo downloads a few small Rust packages the first time:

   ```sh
   .venv/bin/python tools/build_o3i.py     # Windows: .\.venv\Scripts\python tools\build_o3i.py
   ```

   It writes `native/o3i/o3i_native.so` (Windows: `native/o3i/o3i_native.dll`). Git ignores it; do not commit it. Only
   the Linux build was tried so far.
2. Set `BNE_O3I_DIR` to the site folder (the one that holds `tiles`, `objects`, `instr` and `materials`), then start the
   server from the same window. Linux:

   ```sh
   export BNE_O3I_DIR=/path/to/site
   ./run_server.sh
   ```

   Windows, in PowerShell:

   ```powershell
   $env:BNE_O3I_DIR="C:\path\to\site"
   .\run_server.bat
   ```

   Windows, in the Command Prompt (`cmd`):

   ```bat
   set BNE_O3I_DIR=C:\path\to\site
   run_server.bat
   ```
3. Look in the server's log (where it is: [CONTRIBUTING.md](../CONTRIBUTING.md), Logs) for `instruction files:`. One line
   names the area and the build in use, or says why they are off for this run. No such line: the variable did not reach
   the server. Later lines count the buildings taken and the reasons for the others (counts only).

To turn it off, unset `BNE_O3I_DIR` and restart the server. The site folder is never changed.

| Variable | Default | What it does |
|---|---|---|
| `BNE_O3I_DIR` | not set | the site folder; not set: off, and nothing about the world changes |
| `BNE_O3I_VERTS` | `560000` | how many vertices the full buildings of one near tile (about 240 m at Baltimore's latitude) may use. Over it, the buildings that save the most get flat windows and doors. `0`: all of them. No building is left out |

`BNE_O3I_PIN` and `BNE_O3I_PLACE` are set by the server for its own worker processes. Do not set them.

A site is read as it was when the server started. If you publish a new version into the folder, restart the server.

### An older site without a frame record

The server must know where on Earth the site is. That is in one small file, `tiles/<area>/<build>/frame.json`. Sites made
by a newer open3dEarth have it. For an older one, run this in an open3dEarth checkout, with the release the site was
made from:

```sh
python -m compiler.web.frame_record <site> <area> --release <release manifest.json>
```

Without the file the site is not used, and the log says so.

## What is drawn

The map still decides **which** buildings exist. The file decides **how** a building looks, if the same OpenStreetMap
building is in both and passes all these checks:

- it is not one of BeamNG.Earth's landmarks;
- its id is there once on each side, and both outlines agree within about half a metre, nowhere further apart than 1.5 m;
- no road's lanes reach more than 1 m into it, no bridge, tunnel or service road runs through it, and its roof is
  complete;
- it stands on nearly the same ground (within 1 m, and nowhere more than 3 m over it), and it is not too big (at most
  200 m corner to corner and 140,000 vertices).

If one check fails, BeamNG.Earth draws the whole building as it always did, so there should be no gaps and no doubles.

- **Near:** the file's walls, windows, doors, trim and roof, with BeamNG.Earth's own materials tinted to the average colour
  of the file's textures. A roof or wall too light for those materials is a little darker.
- **Farther away, and for collision:** BeamNG.Earth's own simpler buildings, with the file's height, storeys, roof form and colours.
  Where the map gives the roof no shape, it is flat, a lean-to or a gable, the way the file's roof falls.

## What is not

- Ground, roads, curbs, water and trees: as before, from the usual sources.
- The file's own textures. Steps and columns have no collision of their own.
- The far skyline (beyond about 1.6 km).
- Buildings that are in the file but not on the map.
- Large sites: the farthest part must be within 2 km of the site's origin. One area per folder.
- No switch on the settings page, no download, no hosting.
- Not together with the watertight experiment (`BNE_WATERTIGHT=on`): the files are off then, and the log says so.

## If something is missing or broken

| What | What happens |
|---|---|
| The library, the frame record or another needed file is missing or damaged, or the format is newer | off until the next start, one warning in the log |
| One tile's file is missing or damaged | BeamNG.Earth's own buildings there; it is tried again on a later visit |
| A texture is missing or damaged | the file's plain colour for that material; tiles where a building shows it are built again at each visit, not kept |
| One building fails a check | BeamNG.Earth's own building |
| A tile has too many vertices | flat windows and doors on some buildings; none left out |

Every file is checked against a digest (SHA-256) before use. That finds damaged files. It does not prove who made the
site: only use folders from someone you trust.

## For developers

- `native/o3i`: the library. It has a small C interface that `server/o3i.py` calls. `native/o3i/vendor` holds exact copies of
  open3dEarth's two reader crates. Do not edit them: change them in open3dEarth, then run
  `python3 tools/vendor_o3e.py <open3dEarth checkout>` (`--check` only compares) and build the library again.
- `server/o3i.py`: matching, placement and colours. The hooks are in `server/buildings.py` and `server/blockworker.py`.
- Finished tiles made from a file are kept in the cache like others, under a key that names the file's digests, so a new
  version of the site is not mixed with an old one. The mean colours of the textures are kept in the cache folder under `o3i/`.
  Both are only copies and can be deleted.
- `server/tests/data/o3i` holds an invented site and a few cells with something wrong, all written by open3dEarth's tools.
- Tests: `test_o3i_native`, `test_o3i`, `test_o3i_hooks`. Tests that need the library are skipped, with a message,
  where it is not built; such a run does not show that the feature works.
- For a release, a maintainer links the same crate into the server's Rust module (`earthfast`). Its release profile must
  then switch `overflow-checks` on for `o3i`, `o3e-reader` and `o3e-reader-host`, as `native/o3i/Cargo.toml` does.
- The design, its limits and what must be settled in the format before more areas are given out: open3dEarth's
  `research/places/bne1/DESIGN.md`.

## Licences

The reader is open3dEarth's (MIT, see [CREDITS.md](../CREDITS.md)). A site carries its own data and credits: read
its credits page (`credits/index.html`; the short list is `attribution` in each build's `index.json`), and keep them with the folder. Building outlines and ids
come from OpenStreetMap: **© OpenStreetMap contributors**, under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). If you give a site to others, give its
credits and licence with it; the ODbL asks for shared databases made from OpenStreetMap to stay under the ODbL.
