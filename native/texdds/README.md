# Rust mod texture preparation

This installer phase writes DDS files into a private copy of the mod and publishes its texture stamp. Run it on a staging directory before activating the mod. The default application still uses the Python installation path.

```sh
cargo test --locked --manifest-path native/texdds/Cargo.toml
cargo run --release --locked --manifest-path native/texdds/Cargo.toml --bin earth-textures -- mod/texture_sources "$STAGING_MOD"
```

An optional third path points to a trusted build cache. The command prints encoded and reused counts and any bundled fallbacks as JSON. A changed manifest can leave old DDS files in a reused directory. The parent installer owns removal of obsolete files, activation, and rollback.

The library takes the frozen settings and verified local overrides as arguments. The command uses the process environment and bundled images. It performs no downloads. Disabled textures are filtered before file access. The manifest and the previous stamp each have a 4 MiB read limit. A missing manifest describes the empty set. Malformed manifests fail, while damaged stamps trigger verification or rebuilding. Destinations must use relative, portable DDS names. The input, staging area and cache must remain under the caller's exclusive control. Existing links in managed paths are rejected. A stamp is published only after all outputs succeed. Publication is atomic per file.

The planner hashes shared sources once. A matching installed key, size and digest permit reuse. The local build cache is keyed by source and encoder parameters and assumes trustworthy content. A changed key or damaged installed file triggers a cache lookup or encoding. Each batch contains at most 24 jobs. Streaming digest and copy passes use a 128 KiB buffer.

The shared Rust CPU encoder uses image-webp and png to decode images, libm for deterministic operations, and texture-compressor for block compression. The installer uses serde and serde_json to read the manifest and stamp, and sha2 for content keys. The shader and game code consume the original DDS formats. No Python adapter is linked into this executable.
