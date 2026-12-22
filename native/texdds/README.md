# Rust mod texture preparation

This installer phase writes DDS files into a private copy of the mod and publishes its texture stamp. Run it on a staging directory before activating the mod. The default application still uses the Python installation path.

```sh
cargo test --locked --manifest-path native/texdds/Cargo.toml
cargo run --release --locked --manifest-path native/texdds/Cargo.toml --bin earth-textures -- mod/texture_sources "$STAGING_MOD"
```

An optional third path points to a trusted build cache. The command prints encoded and reused counts and any bundled fallbacks as JSON. A changed manifest can leave old DDS files in a reused directory. The parent installer owns removal of obsolete files, activation, and rollback.

The library takes the frozen settings and verified local overrides as arguments. The command uses the process environment and bundled images. It performs no downloads. Disabled textures are filtered before file access. The manifest and the previous stamp each have a 4 MiB read limit. A missing manifest describes the empty set. Malformed manifests fail, while damaged stamps trigger verification or rebuilding. Destinations must use relative, portable DDS names. The input, staging area and cache must remain under the caller's exclusive control. Existing links in managed paths are rejected. A stamp is published only after all outputs succeed. Publication is atomic per file.

The planner hashes shared sources once. A matching installed key, size and digest permit reuse. The local build cache is keyed by source and encoder parameters and assumes trustworthy content. A changed key or damaged installed file triggers a cache lookup or encoding. Each batch contains at most four jobs. The encoder can split one large image across all workers. Streaming digest and copy passes use a 128 KiB buffer.

The shared Rust CPU encoder uses image-webp and png to decode images, libm for deterministic operations, and texture-compressor for block compression. The installer uses serde and serde_json to read the manifest and stamp, and sha2 for content keys. The shader and game code consume the original DDS formats. No Python adapter is linked into this executable.

## Noninteractive mod installation

The earth-install binary runs the confirmed replacement path. Its first argument is the bundle's mod directory containing beamng_earth and texture_sources. The second is the selected game profile. This command can replace the entire unpacked BeamNG.Earth directory, re-enable this mod and clear the game-wide post-update disable flag. Pass --running when the game owns its settings to leave that flag unchanged. Use a disposable profile for testing.

```sh
cargo run --release --locked --manifest-path native/texdds/Cargo.toml --bin earth-install -- mod "$TEST_PROFILE"
```

The command prints a JSON report including installation status, settings changes and any duplicate packed copy. It does not start the game or reload Lua. The embedding launcher must own target selection, user confirmation, game detection and any reload.

The installer locks the selected profile's .bnge-mod-update/lock file. Cooperating installers use the same lock. The source and profile must be separate trusted trees and must stay stable during the update. A complete candidate is built under .bnge-mod-update on the same filesystem as mods/unpacked. The installer links validated existing DDS files where possible and falls back to copying them. It preserves timestamps for unchanged material files to avoid unnecessary repacking by BeamNG. A failed build leaves the installed copy in place.

Activation uses two renames. The game may briefly see no mod between the two operations. If the second rename fails, the installer tries to restore the old tree. A surviving .bnge-mod-update/previous blocks further updates so that a backup is never overwritten. After interruption, inspect the installed tree and the backup before restoring or retiring either one. Game settings are applied separately after publication. A settings error cannot undo an already published update.

## Installing a prebuilt offline bundle

An optional `texture_sources/prebuilt.json` selects the bundled DDS path. The installer applies the same settings and cliff selection before checking the selected records. Each record binds the input digest and encoder parameters to a content key. The key determines the file under `ready/`. A 128 KiB buffer streams the DDS while checking its size and SHA-256 before publishing. The package must be trusted independently. These hashes detect corruption and stale data, and provide no signature.

The offline path ignores the build cache and rejects source overrides. A missing or damaged selected output fails installation unless the existing file and stamp already match the packaged record. Use the normal source package for optional source packs. Both paths write the same stamp format, and `reused` includes files supplied by the bundle.
