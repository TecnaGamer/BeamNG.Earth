# radio

Earth Radio's Rust side (R1; the plan is `~/bnge-tests/earthradio/R1_PLAN.md`): station keys, the stream URL rule,
propagation, horizon, tuner and receiver DSP, plus two features:

- **`db`** (earthfast 668): the directory parsers and the station DB. Adds serde / serde_json, already
  in earthfast's lock at the same versions.
- **`stream`** (weathersynth, feature `radio`): the HTTP/1.1 + TLS client, the playlist / HLS / TS readers and the
  decoder. Adds rustls (ring provider), webpki-roots and symphonia.

Earthfast always includes the directory and tuner bindings. Weathersynth selects the stream client with its
`radio` feature. The server starts radio work when a connection sends a consenting `radio_setup`.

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

Each open checks its destination against the machine's assigned addresses and on-link prefixes,
including globally routable IPv6 prefixes and public IPv4 subnets. A router's public IPv4 address
may be absent from the host's interface snapshot. The check cannot detect hairpin NAT through that
address back to a service on the user's own network.
If the interface snapshot fails, every open is refused (`UrlError::LocalAddresses`) and the
process writes one line to stderr the first time. The station DB build writes one stderr line
with the number of StreamTheWorld mounts whose redirect the URL rule refuses (an https to http
downgrade or an invalid target).

Retuning immediately stops the old PCM queue and shuts down any established socket. The replacement
worker can start when the old worker exits. The accepted wait is up to the remainder of a 5-second
TCP connect or a 3-second DNS lookup. Portable `TcpStream::connect_timeout` supplies a socket for
shutdown only after it returns, and system DNS lookup is also blocking.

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

## Weekly FCC pack

The data-repository dataset name is `radio-fcc`. Publish its immutable weekly shard directory first, then
replace `radio-fcc/manifest.json` atomically. The server reads it from the configured BeamNG.Earth-data Pages base.
An example manifest is

```json
{"format":2,"built":"2026-11-29","tiles":[
  {"tile":"am_12_07","bytes":1684,"sha256":"8e172cef3a0a5d8dce2816e6dbd390b0356b587ccb5dfc06cf62e8c96de89b0a"},
  {"tile":"fm_12_07","bytes":1892,"sha256":"b32c0fd28db0338edc9f629fa61885509cad3f4eee29205bbaf6a04c131c972c"}
]}
```

Each listed file is `radio-fcc/<built>/<tile>.txt`. Its tile name is `fm_YY_XX` or `am_YY_XX` with two
decimal digits per index. YY is floor((latitude + 90) / 10), clamped to 0–17. XX is floor((longitude + 180) / 10)
with longitude wrapped to [−180, 180). List each nonempty tile once. `bytes` is the exact positive file length
and `sha256` is the lowercase hexadecimal SHA-256 of those same bytes, including line endings, before HTTP
compression. A tile contains the public FCC list=4 pipe rows for that band and transmitter cell, one per line,
in facility/call order. Use the S7 FM/AM field layout illustrated in
`tests/fixtures/sources/fmq.txt` and `amq.txt`. UTF-8 and Latin-1 input are accepted. The manifest cap is
128 KiB. Each shard holds at most 16,384 records within 4 MiB for FM or 8 MiB for AM.

The reader intersects nearby shards with the 230 km listening area and includes AM out to 1,400 km at night.
It verifies length and digest on downloads and disk reads. Shard cache keys include the expected digest.
A listener adopts a manifest after all its selected shards verify. On a failed update the server checks
cached manifest generations newest first. It selects shards again at the current fix and nighttime AM
centre. Same-date corrections have a publication sequence in the cache. Manifest freshness is seven days.
A cached pack can supply a stale answer for up to 60 days.
A missing pack leaves the other enabled sources available.

## Server controls and test mode

The `sources` keys are `fcc`, `wikidata`, `icecast`, `wb`, `radiogarden`, `tunein`, `iheart` and
`streamtheworld`. The four third-party directories require explicit true in the connection's settings. A false
boolean under the same key in the data repository's `cdn.json` object `radio` disables that source for all
connections, including its cached inputs. For example, `{"radio":{"tunein":false}}` disables TuneIn.
The server checks the switch during refresh and uses the existing CDN switch TTL. Radio-browser uses DNS
discovery and a 1° search centre. Wikidata uses a 0.5° centre. Directory responses and the built catalogue live
under the managed `radio/` cache. Each catalogue key includes the directory query and raw content hashes,
enabled sources, region rules, catalogue format, build centre, night mode and local town inputs.
The server remembers HTTP failures it can attribute to a single station URL. The one-day `radio/health.json`
file stores station keys, URL hashes and expiry times. A 403, 404 or 410 suppresses that URL for six hours.
A 429 or 503 suppresses it for at least a minute. S6 handles failures among multiple alternate URLs internally.

Wire frequencies use MHz on FM1, FM2 and WB, and kHz on AM. The numeric argument to the band command runs
from 0 (FM1) through 3 (WB). A seek or step takes a signed direction. Seek, scan and autostore wait up
to three seconds for reception data. If the refresh fails or arrives too late, the acknowledgement carries
the original `cmdId` and `msg="unavailable"`. Manual tune, step and band controls can run while an earlier
command waits. Match acknowledgements by `cmdId`. Weather and radio share the existing child
protocol documented in the weathersynth README. In particular, a child must advertise
the radio object before the first radio snapshot.

`BNE_RADIO_TEST=on` advertises `hello.radioTest="on"`. With `BNE_RADIO_TEST=fixture`, hello advertises
`"fixture"`. The server creates two local FM stations at the fix, on 97.1 and 97.3 MHz. The synth receives
`--radio-fixture native/radio/tests/fixtures` and URLs under `http://fixture.example/`. Use a fixture-enabled
synth for this mode. The directory service and click counter stay offline.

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
