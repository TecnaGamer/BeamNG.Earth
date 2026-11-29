# radio

Earth Radio's Rust side (R1; the plan is `~/bnge-tests/earthradio/R1_PLAN.md`): station keys, the stream URL rule,
propagation, horizon, tuner and receiver DSP, plus two features:

- **`db`** (earthfast, feature `radio`): the directory parsers and the station DB. Adds serde / serde_json, already
  in earthfast's lock at the same versions.
- **`stream`** (weathersynth, feature `radio`): the HTTP/1.1 + TLS client, the playlist / HLS / TS readers and the
  decoder. Adds rustls (ring provider), webpki-roots and symphonia.

S0 (2026-11-28) is the skeleton: every module is empty and says what goes in it and in which slice (`src/lib.rs`
has the table). Both users link the crate only behind their off-by-default `radio` feature, and nothing calls it.

```
cargo test --locked --all-features       # no network: the TLS test writes a ClientHello into memory
cargo run --release --locked --features stream --example depsize   # the size the stream crates add (S0_DEPS.md)
```

## Station opens (S6)

`stream::station::play` runs one station open on its slot thread for weathersynth's live process: the voice's URLs in
order (at most 4), each through `Attempt::get` (urlrule on every hop), then sniff, pls / m3u (each entry checked),
HLS (master, media, segments from the live edge; TS demuxed to ADTS, packed audio's ID3 tag dropped; encrypted or
fMP4 refused), ICY metadata removed (titles cleaned into the `Report`), and the decoder into the slot's ring. A URL
that never reaches the decoder moves on to the next; reasons are a fixed vocabulary (`Reason`), never peer text.
`stream::slot::Tap` is the audio worker's handle on one connect generation: `try_pull` / `try_status` only try the
PCM lock and never allocate. `stream::fixture` (feature `fixture`, never in a release build) serves the same path offline from files read into
memory once (tests, `radio-probe --fixture`, `live-serve --radio-fixture`): a name grammar, no disk access after the
start, a resolver that answers one public address that is never dialled, and for long simulations a virtual clock
with a live HLS playlist. Request budgets: an open's traversal (redirects, playlists, entries, the HLS master and
media playlists) has 48 requests; HLS playback has no lifetime cap, each fetch up to 8 wire requests. Every wire
request (redirect hops and idle-connection replays included) is charged to its checked destination host's rolling
minute, shared by all slots and kept across reopens (limits.rs): 60 a minute outside HLS playback, for HLS a ceiling
from the stream's cadence (`station::hls_ceiling`: 2 x (segments + reloads a minute) + 30, e.g. 510 for 0.5 s
segments, 90 for 6 s), never above 600. A full budget waits within the request's deadline, never fails a stream.

## Directory and tuner limits

Request radio-browser pages of at most 5,000 rows. The parser also accepts cached
batches of up to 16,384 rows within 8 MiB. NOAA CCL inputs can contain up to
8,192 county coverage rows within 4 MiB.

The catalogue keeps up to eight physical transmitters per service and frequency,
ordered by distance to the refresh centre with station key as the tie-breaker.
Frequency-only matching searches nearby physical transmitters within 60 km.
Each directory has a two-million-comparison matching allowance. A call-only
directory stream can use a unique facility's location for a separate estimated
channel. Attaching its URL to the licensed entry requires matching frequency
and location within reach, or the exact P963 URL from Wikidata for that facility.

Supply the UTC second and its millisecond offset on each tuner tick. AM sky
fading advances at quarter-second game-time boundaries.

## Dependencies (reviewed 2026-11-28)

Every outside crate is pinned with `=` in `Cargo.toml` (the direct ones) or by the lock files (the rest): this
crate's `Cargo.lock`, weathersynth's and earthfast's. Each lock pins the crates.io sha256. All three locks hold the
same versions. A new version, or a new crate in a lock, is a new review. The full notes are in
`~/bnge-tests/earthradio/S0_DEPS.md`.

How they were checked:
- **Source.** Each crate's tarball against its upstream git tree at the commit in `.cargo_vcs_info.json`. They are
  identical except for packaging files, plus ring's `pregenerated/` (see below) and rustls' generated `README.md`.
- **Checksums.** Cargo.lock's checksums against the crates.io API.
- **Advisories.** RustSec: none open for these versions. rustls 0.23.46, rustls-webpki 0.103.16 and webpki-roots
  1.0.11 are the first versions with the fixes for RUSTSEC-2026-0346..0349, -0382 and -0381, so **never pin these
  three lower**.
- **Build scripts.** All of them were read:
  - ring: compiles its C and assembly with `cc`. Perl and nasm run only in a git checkout, never from crates.io.
  - rustls: an empty `main` unless the nightly-only `read_buf` feature is on (it is off).
  - num-traits: autocfg runs `$RUSTC` on one probe expression in `OUT_DIR`.
  - libc: sets cfgs from rustc's version (already reviewed for cpal).
  - Every other crate has `build = false`.
- **Code.** No process spawning, network or file access in the code we compile, except:
  - `std::fs::File` as a `MediaSource` (symphonia), and PEM file helpers (pki-types). We never call either.
  - rustls' `KeyLogFile`, which reads `SSLKEYLOGFILE` only when a config installs it. **Never install it.** The
    default is `NoKeyLog`.
  - symphonia has no `unsafe` in any of its 9 crates.

| Crate | Version | Licence | Why |
|---|---|---|---|
| rustls | 0.23.46 | Apache-2.0 / ISC / MIT | TLS client; `default-features = false`, features `ring`, `std`, `tls12` (no aws-lc-rs, no logging, no brotli / zlib) |
| ring | 0.17.14 | Apache-2.0 AND ISC (fiat: Apache-2.0 / MIT / BSD) | rustls' crypto provider |
| rustls-webpki | 0.103.16 | ISC | certificate verification |
| rustls-pki-types | 1.15.1 | MIT / Apache-2.0 | shared types |
| webpki-roots | 1.0.11 | CDLA-Permissive-2.0 (data) | Mozilla's root store as constants |
| untrusted, subtle, zeroize, getrandom 0.2, once_cell | 0.9.0, 2.6.1, 1.9.1, 0.2.17, 1.21.4 | ISC, BSD-3-Clause, MIT / Apache-2.0 | ring / rustls internals |
| symphonia (+ core, common, metadata, bundle-mp3, codec-aac, codec-vorbis, format-ogg, bundle-flac) | 0.6.1 | **MPL-2.0** | decoders; `default-features = false`, features `mp3`, `aac`, `ogg`, `vorbis`, `flac` |
| lazy_static, log, smallvec, bytemuck, num-complex, num-traits, regex-lite | 1.5.1, 0.4.35, 1.16.3, 1.25.2, 0.4.6, 0.2.19, 0.1.9 | MIT / Apache-2.0 (bytemuck also Zlib) | symphonia internals |
| cc, find-msvc-tools, shlex, autocfg | 1.10.0, 0.1.15, 2.0.1, 1.5.1 | MIT / Apache-2.0 | build-time only |

Licences other than MIT / Apache / BSD:
- **symphonia, MPL-2.0.** File-level copyleft. We use the files unmodified from crates.io and name them in
  CREDITS.md, which keeps us within it. Changing a symphonia file would mean publishing that file.
- **webpki-roots, CDLA-Permissive-2.0.** A permissive data licence for Mozilla's CA list.
- **ISC** (ring, rustls-webpki, untrusted). Permissive, MIT-equivalent.

**Prebuilt objects in ring (Windows).** For x86_64 Windows, gnu and msvc alike, ring links 12 COFF objects from
`pregenerated/*-nasm.o` instead of assembling them. We reassembled each one from its shipped `.asm` with nasm 3.02
(`-f win64 -Xgnu -gcv8`, ring's own flags). Code, data, unwind tables, relocations and symbols are identical; only
the CodeView debug section differs, because it holds build paths. Linux assembles the `.S` text files with the C
compiler (zig cc). The `.asm` / `.S` files are perlasm output. They were not regenerated from the `.pl` files,
because that means running the crate's Perl.

**Not compiled for our targets** (in the locks only because cargo resolves every platform): windows-sys 0.52 and
its windows_* target crates (ring on aarch64 Windows), wasi, serde_derive / syn 3 (serde's version pin). The vendor
tool stubs them (`native/weathersynth/tools/vendor_reviewed.py`).
