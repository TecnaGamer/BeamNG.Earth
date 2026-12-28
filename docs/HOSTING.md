# Hosting: BeamNG.Earth's CDN and backend

This page explains how BeamNG.Earth's own data hosting and backend services are set up: where each file comes from,
who builds it, how it is cached, and what it costs. It is written for two groups of readers:

- people who want to **run their own CDN** (or a private mirror for a group of players), and
- people who want to **contribute to, review or suggest changes to** the backend.

You do not need any of this to play. The game works without the project's CDN: every dataset on it has a fallback
to the original open sources, so the CDN only makes the world load faster and takes load off those sources.

Related pages: [SOURCES.md](../SOURCES.md) (every host the client talks to, as players see it),
[TELEMETRY.md](../TELEMETRY.md) (what the collector receives and keeps), [hosting/](../hosting/README.md) (the
deploy script, service wrapper and unit files).

## Contents

1. [Architecture](#architecture)
2. [Bucket and domain](#bucket-and-domain)
3. [The Cloudflare cache rule](#the-cloudflare-cache-rule)
4. [The switch file (cdn.json)](#the-switch-file-cdnjson)
5. [Datasets on the CDN](#datasets-on-the-cdn)
6. [The data repository and its workflows](#the-data-repository-and-its-workflows)
7. [The collector service](#the-collector-service)
8. [The on-demand aerial builder](#the-on-demand-aerial-builder)
9. [Signed decision archives](#signed-decision-archives) (and the [lidar road heights](#lidar-road-heights))
10. [Client settings (environment variables)](#client-settings-environment-variables)
11. [Run your own CDN, step by step](#run-your-own-cdn-step-by-step)
12. [Costs](#costs)
13. [Contributing and suggesting changes](#contributing-and-suggesting-changes)

## Architecture

```
  GitHub: TecnaGamer/BeamNG.Earth-data (public)
  +-----------------------------------------------------------------+
  | cdn.json - the switch file: which CDN datasets players use      |
  | GitHub Actions                                                  |
  |   data (weekly)  bnwt (monthly)  tiles / dem / aerial (by hand) |
  |   build jobs: no secrets  ->  upload jobs: checker + aws-cli    |
  | GitHub Pages: dataset manifests (and a fallback copy of files)  |
  +-------------------------------+---------------------------------+
                                  | S3 API uploads (R2 token in repo secrets)
                                  v
  +-------------------------------+   custom domain    +-------------------------------+
  | Cloudflare R2 bucket          | -----------------> | tiles.tgforever.net           |
  | bnge-tiles                    |                    | Cloudflare edge cache         |
  |  s2wc/  dem/  aerial/  bnwt2/ |                    | (cache rule "R2 tiles";       |
  |  dec/ lz/ data/ osmtags/      |                    |  /bnwt* goes straight to R2)  |
  +-------------------------------+                    +---------------+---------------+
                ^                                                      |
                | S3 API uploads                                       | HTTPS GET, range reads
                |                                                      v
  +-------------+---------------------------+          +-------------------------------+
  | small always-on Linux box               |          | player's PC                   |
  |  collector (native/serverlist, Rust)    | <------- |  BeamNG.Earth server (server/)|
  |   behind a TLS reverse proxy:           |  HTTPS   |  - reads the CDN first        |
  |   earth.tgforever.net                   |          |  - falls back to the original |
  |   /servers /telemetry /report           |          |    open sources               |
  |   /aerial/request -> spool folder       |          |  - asks for aerial builds     |
  |  aerial builder (holds bucket creds)    |          |    (anonymous, opt-in)        |
  |  decision builder (signing key; planned)|          +-------------------------------+
  +-----------------------------------------+
```

The main ideas:

- **Static files only.** The CDN is a bucket of immutable files behind Cloudflare's cache. There is no application
  server in front of the data; the player's own BeamNG.Earth server reads the files.
- **A fallback for everything.** If a file is missing, the CDN is down or a dataset is switched off, the client uses
  the original open source (Sentinel-2 cloudless 2016 from EOX, Mapterhorn's tile endpoint, Overture's files, and so on).
- **Builds run in public.** Most data is built by GitHub Actions in the public data repository, so anyone can read
  the exact code and inputs. In the aerial and BNWT workflows, the jobs that build run without secrets; only small,
  simple upload jobs hold the bucket token.
- **Only the project's machines write.** Nothing a player's machine makes is ever served to others. Players can only
  *ask* for a build (an aerial cell), and the request contains nothing about who asked.
- **A kill switch.** R2 bills per request and has no spending cap, so one file in the data repo (`cdn.json`) turns
  each dataset on or off for every player within about an hour.

## Bucket and domain

| | |
|---|---|
| Storage | a Cloudflare R2 bucket, `bnge-tiles` |
| Public address | the custom domain `https://tiles.tgforever.net`, connected to the bucket in R2's settings (*Settings > Custom Domains*) |
| Writes | the S3-compatible API at `https://<account id>.r2.cloudflarestorage.com`, with `aws-cli` |

Why R2: it has no egress (download) fees, and with a custom domain Cloudflare's edge cache answers most reads, so
most player traffic costs nothing. Do not use the bucket's `r2.dev` address for players: it is rate-limited and meant
for testing only.

**API tokens.** Create them under *R2 > Manage API tokens*:

- **Object Read & Write**, scoped to this one bucket. This is enough for the aerial, tiles, dem and data uploads.
- The **bnwt** workflow also lists the bucket (`aws s3 ls`) to find the shards that are already done, so its token
  must also be allowed to **list** objects. (The tiles and dem workflows list too, to resume.)
- Give each machine or repository its own token, so one can be revoked without breaking the others.

Uploads use `aws-cli`. With aws-cli 2.23 or newer, set `AWS_REQUEST_CHECKSUM_CALCULATION=when_required` and
`AWS_RESPONSE_CHECKSUM_VALIDATION=when_required`; otherwise R2 refuses multipart uploads with `InvalidPart`.

## The Cloudflare cache rule

One Cache Rule on the zone, named **"R2 tiles"** and placed first:

- **When:** host is `tiles.tgforever.net`, the path does **not** end with `.json`, and the path does **not** start
  with `/bnwt`:

  ```
  (http.host eq "tiles.tgforever.net" and not ends_with(http.request.uri.path, ".json")
   and not starts_with(http.request.uri.path, "/bnwt"))
  ```

- **Then:**
  - Cache eligibility: **Eligible for cache**.
  - Edge TTL: **use the cache-control header if present, bypass the cache if not**. So an object is cached at the
    edge only when its upload set a `Cache-Control` header (see the table in [Datasets](#datasets-on-the-cdn)).
  - Status code TTL: **404 cached for 1 day** (most 404s are "no pack here, open sea" and never change).
  - Browser TTL: **respect origin**.

**Why `.json` is excluded:** JSON files on the CDN are small, changing index files (aerial coverage, BNWT indexes,
dataset manifests, shard records). They must reach players quickly after a build, so they always come from R2.

**Why `/bnwt` is excluded:** BNWT parts are files of up to 400 MB that the client reads with HTTP range requests.
On a cache miss, Cloudflare first pulls the **whole file** from R2 before it answers the range: one range read of a
400 MB part took **8.9 s** on a miss, against about **0.3 s** straight from R2 (a cache hit took 0.13 s). Most BNWT
reads are first visits to a place, so most would be misses. If the parts are ever cut to about 32 MB, caching them
could be turned back on.

**Size limit:** Cloudflare's free plan caches files up to 512 MB. That is why every large archive on the CDN
(BNWT, the OSM road tags) is cut into parts of at most 400 MB.

**Testing the cache:** use a `GET`, not a `HEAD`. A `HEAD` request (`curl -I`) can report `cf-cache-status: DYNAMIC`
even for a cached file.

```sh
curl -s -o /dev/null -D - https://tiles.tgforever.net/s2wc/v1/9/32/22.bngp | grep -i -E "cf-cache-status|cache-control"
# cf-cache-status: HIT once the file is in that edge's cache (the first read there is a MISS)
```

## The switch file (cdn.json)

`cdn.json` lives at the root of the data repository and is read raw from GitHub
(`https://raw.githubusercontent.com/TecnaGamer/BeamNG.Earth-data/main/cdn.json`; `server/cdn.py`). The client
reads it at start and at most once an hour, and keeps the last copy on disk. If it cannot be read, or a dataset is
not listed, that dataset is **off** and the client uses the original sources. An example switch file (the data
repo holds the current file):

```json
{"imagery":   {"bngs2":  {"enabled": true, "max_zoom": 13, "max_lat": {"14": 50}},
               "bngaer": {"enabled": true, "request": true}},
 "dem":       {"bngmt":  {"enabled": true, "release": "0.0.13"}},
 "decisions": {"enabled": true, "request": false},
 "lidarz":    {"enabled": true}}
```

| key | turns on | options |
|---|---|---|
| `imagery.bngs2` | Sentinel-2 packs for the distant land | `max_zoom` (12 = the JPEG packs; 13 or 14 = the WebP packs), `max_lat` (where a zoom's packs end) |
| `imagery.bngaer` | the 1 m aerial packs | `request: false` = never ask for on-demand builds |
| `dem.bngmt` | the Mapterhorn z0-12 elevation packs | `release`: which Mapterhorn release's packs to read |
| `decisions` | the signed decision archives | `request: true` = ask for missing blocks (only when the collector supports it) |
| `lidarz` | the signed lidar road heights | none |
| `snowpack` (planned) | the planet snow pack | `{"enabled": true, "version": "v1"}` is added once, last, after 8 good builds. Set `enabled` to false to turn it off. |

The snowpack key is currently absent. The six-hourly build workflow never edits `cdn.json`.

The `bnwt` and `cip` keys (`{"enabled": true, "release": "2026-11-18.0"}`; `cip` may also name a `build`) turn the
[BNWT archives](#prebaked-world-input-tiles-bnwt-bnwtformatrelease) and the [compact per-cell inputs](#compact-per-cell-inputs-cip-cipformatreleasebuild) on for
a server reading that Overture release; a server reading another release (the `overture` key, `server/overturepick.py`)
uses the sources until the key names a release built for it. `BNGE_BNWT_URL` and `BNE_V2_CIP` override them.

Changing `cdn.json` reaches every player within about an hour, without a release. Treat an edit like a release.

## Datasets on the CDN

All paths are relative to the bucket root, which is also `https://tiles.tgforever.net/`.

### Overview

| path | what | built by | how often | `Cache-Control` | edge cached |
|---|---|---|---|---|---|
| `s2wc/v1/{z}/{px}/{py}.bngp` | Sentinel-2 photo packs | data repo `tiles` | by hand | `public, max-age=2592000, immutable` (30 days) | yes |
| `dem/mapterhorn/<release>/{z}/{px}/{py}.bngp` | Mapterhorn elevation, z0-12 | data repo `dem` | by hand, per Mapterhorn release | `public, max-age=2592000, immutable` | yes |
| `dem/mapterhorn/<release>/index.bin` | which packs exist | data repo `dem` | once per release | `public, max-age=86400` | yes |
| `dem/mapterhorn/<release>/download_urls.json` | Mapterhorn's file list for that release (staged by `tools/mirror_mt_release.py`; the client reads the pinned copy before the live list) | data repo `dem` | once per release | `public, max-age=31536000, immutable` | yes |
| `dem/mapterhorn/archives.json` | the binding of Mapterhorn's regional archive copies (each mirror's ETag) to the listed release's MD5 (`tools/build_mt_bindings.py`; the client reads z13+ only from a bound copy) | data repo `mt-bindings` | by hand, per Mapterhorn release (`--merge` keeps what still holds) | `public, max-age=86400` (the client reads it daily) | yes |
| `aerial/v1/g<gen>/{z}/{px}/{py}.bngp` | 1 m aerial packs | data repo `aerial`; the builder box | by hand; on demand | `public, max-age=31536000, immutable` (1 year) | yes |
| `aerial/v1/cov/<rx>/<ry>.json` | aerial coverage per region | the same | after every build | `public, max-age=300` | no (`.json`) |
| `aerial/v1/_cells/<x>_<y>.json` | per-cell build records | the same | after every cell | `no-cache` | no |
| `bnwt<FORMAT>/<release>/...pmtiles` | prebaked world input tiles | data repo `bnwt` | monthly | `public, max-age=31536000, immutable` | no (`/bnwt`) |
| `bnwt<FORMAT>/<release>/*.json` | BNWT indexes, manifests, shard records | data repo `bnwt` | monthly | `no-cache` | no |
| `dec/d<FORMAT>/<vkey>/...` | signed decision archives | the builder box | after each release | see [below](#signed-decision-archives) | see below |
| `lz/lz<FORMAT>/<lkey>/...` | signed lidar road heights | the builder box | when roadz's rules or the map change | as the decision archives | as the decision archives |
| `data/<dataset>/<key>/...` | mirror of the weekly datasets | data repo `data` (`tools/mirror_data.py`) | weekly | `public, max-age=31536000, immutable` | yes |
| `data/<dataset>/<key>/manifest.json` | marks a complete copy | the same | weekly | `public, max-age=3600` | no (`.json`) |
| `osmtags/<key>/osmtags*.pmtiles` | OpenStreetMap road tags | data repo `data` (job `osmtags`) | weekly | `public, max-age=31536000, immutable` | yes |
| `osmyears/<key>/osmyears*.pmtiles` | OpenStreetMap building construction years | data repo `data` (a job like `osmtags`) | weekly | `public, max-age=31536000, immutable` | yes |
| `osmcolours/<key>/osmcolours*.pmtiles` | OpenStreetMap building and part colours | data repo `data` (job `osmcolours`) | weekly | `public, max-age=31536000, immutable` | yes |
| `snowpack/v1/<build>/<x>/<y>.bsp` | 4° × 4° snow shards | planned data repo `snowpack` workflow | each GFS cycle | immutable | yes |
| `snowpack/v1/<build>/manifest.json` | input digests and shard inventory | same | once per build | immutable | no (`.json`) |
| `snowpack/v1/index.json` | last 28 complete builds | same | after each good build | revalidate | no (`.json`) |

A **pack** (`.bngp`, `server/tilepack.py`) holds the 8 x 8 tiles of one zoom under a tile three zooms up, so one
request fetches 64 tiles. A pack that does not exist (a 404) means "no tiles here" (open sea, or nothing built);
the client remembers a 404 from the tile host for 30 days, so upload a dataset completely before switching it on.

Keys like `<release>`, `<gen>` and `<key>` make the data files **immutable**: a rebuild writes new paths instead of
changing old files. That is what makes the long cache times safe. The exceptions are the small files that say what
exists (coverage files, indexes, manifests, records), which change in place and get short lifetimes or none, and the
decision blocks (see below).

### Sentinel-2 photo packs: `s2wc/v1/`

- **What:** ESA WorldCover's 2021 Sentinel-2 composite (CC BY 4.0), tone-mapped into Web Mercator tiles: JPEG for
  zooms 3 to 12, WebP for 13 and 14 (zoom 14 only to 50 degrees latitude). The client uses them for the distant land,
  ahead of USGS and EOX, and (since 2026-11-23, "bngs2fine") enlarged for the nearer ground outside the US and the
  regional services, the 3D map's globe and the world map; EOX's 2016 mosaic (CC BY 4.0) only at sea and as the
  fallback. EOX's 2018+ mosaics are CC BY-NC-SA 4.0: nothing the project publishes may hold their pixels.
- **Built by:** `tools/build_s2_packs.py`, run by the data repo's `tiles` workflow, one job per zoom-5 region. Zoom 13
  and up is resumable: a finished region leaves a marker under `s2wc/v1/_done/<zoom>/`.
- **How often:** by hand. The source composite does not change.
- **Size:** the zoom-13 WebP packs of all land are about 83 GB.

### Mapterhorn elevation: `dem/mapterhorn/<release>/`

- **What:** [Mapterhorn](https://mapterhorn.com/attribution)'s `planet.pmtiles`, zooms 0 to 12, repacked into packs
  with the tile bytes **unchanged**. Mapterhorn allows storing and redistributing its tiles with attribution, and its
  maintainer asked apps to use the archives instead of the tile endpoint. The client reads zooms 0 to 12 here and asks
  Mapterhorn's endpoint only for the deeper zooms.
- **Files:** the packs, `index.bin` (which packs exist; written last, and the client uses a release only once it is
  there) and `release.json`.
- **Built by:** `tools/build_mt_packs.py` in the data repo's `dem` workflow. It reads the archive with range reads
  (never stores it whole), checks the archive's ETag on every read, and checks its MD5 before writing `index.bin`.
- **How often:** by hand, for each new Mapterhorn release.
- **Zooms 13 and deeper** are not on the project's host: the client reads them straight out of Mapterhorn's regional
  archives (`6-<x>-<y>.pmtiles`, one per zoom-6 tile with lidar, listed in Mapterhorn's `download_urls.json` with
  their size and MD5) by HTTP range reads, from Source Cooperative's mirror
  (`https://data.source.coop/mapterhorn/mapterhorn/<name>`) first, then `https://download.mapterhorn.com/<name>`, and
  only when neither can be read from the tile endpoint (`server/mtarchive.py`). Each archive's header and leaf
  directories are cached under `<cache>/dem/mtarchive/<md5>/` (a new release is a new folder). A mirror's copy is
  read only once it is proven to be the listed release: its ETag is the list's MD5 itself (a file stored in one
  part), or the **binding file** below ties that ETag to the MD5; every read carries `If-Match` with it. Tiles next to
  each other in the archive come in one read.
- **Binding file:** `dem/mapterhorn/archives.json` on the tile host, built by `tools/build_mt_bindings.py --out
  archives.json [--names ...] [--mirrors data.source.coop ...] [--max-gb N] [--merge old.json]` (exit status 3 when it
  was asked to hash and bound nothing; exit status 2 for a `--names` the list does not hold; it never writes a binding
  of no entry, nor replaces `--out` with one: an empty binding is a withdrawal, published only by hand, below): each mirror's copy of each archive read whole (4 range reads of 64 MiB in
  flight on kept connections, `If-Match` its ETag) through MD5; a copy whose MD5 is the list's gets its ETag recorded. Without an entry (and
  for multipart copies, whose ETag is not their MD5) the client uses the tile endpoint for that archive. Every archive
  once per mirror per Mapterhorn release (8.9 TiB per mirror for release 0.0.13): start with the regions players
  visit; `--merge` keeps the entries still valid for a new release. `Cache-Control`: a day (`max-age=86400`); the
  client reads it again daily.
- **Endpoint sessions (tq187, tq205b/tq205c):** the elevation source of a server run is chosen once, at its start, before
  any worker process and any cache key (`dem.start_endpoint_session`), and never changes in the run. The run is an
  *endpoint session* (the live tile endpoint is its complete source of zooms 13 and deeper; no archive or mirror
  is asked; everything it builds is keyed by a random token of that start, so no built item, plan or block is found
  under the pinned release's keys, shared, baked or mirrored, and every such start is cold for them; its heights
  can still come from the pinned DEM cache: a decoded tile of the pinned release already in the local decoded-tile
  cache, `dem/decoded/`, is read as a hit, only none is written; tq334: a tokened session reads no decoded mirror) when
  - the binding file is empty, or definitively absent (404, the CDN's HTML page, not a binding) with no older copy
    on disk (with one, the older copy is kept, as the workers keep it), or
  - the **start place** (`startplace.start_point`: the level select's place, else where the car was last, else the
    newest recent place) needs an archive with no readable copy: one of the file list's archives under the start
    point or within about 25 km of it (`mtarchive.START_REACH_M`; an approximation: the great-circle distance on
    the mean sphere to the nearest point of each neighbouring zoom-6 tile, ~0.5 %, `dem.start_tiles`), by the file
    list and the binding the workers will read (below), that the binding does not tie to the listed MD5 and
    size, or whose bound copies an earlier run all found changed (`If-Match` answered 412, kept in the archive's
    `meta.json`). An unbound archive counts as readable only once a run has proven a one-part copy of it (ETag =
    MD5).

  Anything unknown at the start (no start place yet, no file list, no binding to be read, offline, a host down) is
  a pinned session, as before. The start's reads (binding, file list; CDN, then Mapterhorn) share one 20 s budget
  (`dem.START_DEADLINE_S`, inside the launcher's 120 s wait for the server). A read the budget cuts short is one
  more failed read: an older copy on disk is kept (stale-if-error) as for any other failure and the choice rests on
  it (either mode, an endpoint session included); with no older copy to keep the start is unknown, a pinned
  session, and says so in the log. A snapshot already saved (the binding, when the budget runs out on the file
  list) stays the run's (r205i). **One snapshot per run (r205h):** the start keeps its copy of the binding
  or the file list while it is younger than the age at which a worker would read it again (a day, seven days),
  otherwise reads it again and writes it there (a copy's bytes and age come from one open file). The exact bytes the
  choice read are then this run's snapshot: written under `dem/mtarchive/<ns>/start/` in files of
  that launch's own (a per-launch token in the name, never another launch's file, even with the same bytes; r205j)
  and named to
  every worker by `BNGE_MT_START_BINDINGS` / `BNGE_MT_START_LIST` (set by the start, never inherited; the cache
  never evicts nor clears that folder, `cache.RUN_KEEP`, and the server's main process touches its snapshots every
  10 minutes and writes one again if it is gone, so the 30-day prune any start makes there, by the age it reads
  just before each removal, never removes a running server's; r205i), and every
  process of the run reads them and never refreshes either for the rest of the run, so no worker sees newer
  metadata than the choice (another server sharing the cache and rewriting the files changes nothing either). A
  read that fails at the start keeps the older copy (stale-if-error) and that copy is the run's, logged once; a
  newer answer waits for the next start. A snapshot that cannot be written is none (the workers read as before) and
  a place's choice that would rest on it is unknown, a pinned session. A start with no place reads no file list,
  which is then not frozen. An empty binding (`{"format": 1, "archives": {}}`), like an absent one with no older
  copy on disk, binds no archive anywhere: an endpoint session on every launch, whatever copy was on disk before.
  **A 404 does not withdraw a binding (by design):** a player with a valid older binding on disk keeps those bytes
  when the file answers 404 (or the CDN's HTML page, or something that is no binding), as for any failed refresh,
  and its place choice rests on them, so a bound start can stay pinned. To withdraw the archives, publish an empty
  binding (`{"format": 1, "archives": {}}`), never delete the file: the empty one replaces the older copy at each
  player's next refresh of it (once their copy is a day old).
  Only an empty `archives` withdraws: a nonempty one none of whose entries is valid (every mirror unsupported or its ETag not exactly one strong tag `"..."`: no weak `W/"x"`, bare token or `*`; a bad
  MD5, a name no file list the client accepts can hold, such as `6-64-0.pmtiles` (the list's own tile rule,
  `mtarchive.z6_coord`: digits under 64), a size that is no positive JSON integer such as `1e999`; `mtarchive.NoValidEntry`) is a failed refresh, logged once as a warning, the older copy kept and never
  replaced (with none, the start is unknown: pinned). The file list's zoom-6 entries likewise: a `max_zoom` that is no JSON integer in 0-30 (`1e999`, `16.0`, `"16"`) or a tile name out of range makes the whole list a failed read (`dem.check_coverage_items`: the live list, then the older copy). **Size caps (r205k):** the binding is read to 1 MiB at most
  (`mtarchive.BINDINGS_MAX_BYTES`; 3.4 KB holds 18 archives) and the file list to 4 MiB (`LIST_MAX_BYTES`, ~26x the
  0.0.13 list's 162 KB): a larger answer, `BNGE_MT_BINDINGS` file, copy on disk or run snapshot is a failed read
  (stale-if-error, never a withdrawal, never saved). A list refused for its size leaves that release with no
  regional archive at all (every zoom 13+ read is the tile endpoint's stand-in, builds short), logged once as a
  warning (`dem.warn_list_too_large`). **Condition of activating a release:** the release's `download_urls.json` must
  be at most `LIST_MAX_BYTES`; the client's switch (`cdn.dem_release`) cannot check it, so it is checked when the
  list is staged: `tools/mirror_mt_release.py --out` refuses a larger list (exit 2): switch `dem.bngmt.release` on only
  after it staged the list. A larger list needs a client release with a larger cap first. The staging check is the
  client's own (`dem.check_release_list`: the cap, then everything `dem.read_file_list` refuses, such as a `max_zoom`
  of 31 or a tile `6-64-0`), so it refuses (exit 2) any list every client would reject whole; run it with the
  project's Python (it needs the native module). `tools/build_mt_bindings.py` puts its `--list` through the same
  check and reads its own output back with the client's parser and cap (`mtarchive.bindings_of`,
  `BINDINGS_MAX_BYTES`) before writing it (exit 2 otherwise, nothing written).
  A binding that gains the archive mid-run changes nothing until the
  next start; a player who starts in an unbound region and drives or teleports into a bound one stays on the
  endpoint for that run (slower first visit there, nothing kept, heights consistent).

  **Known limitation (tq205c, by decision): the mode is never changed in a run and the server is never restarted to
  change it.** The start place is a prediction made before the game connects (the server starts before the level
  select; the prediction is the last session's pick or position). A pinned session whose first place, or a later
  teleport or long drive, lands in an unbound archive still builds short there for the rest of the run: its zoom 13
  and deeper reads fault, and the roads wait out the short-retry backoff (`roads.short_retry_s`: 3 s doubling to
  120 s, tq206) instead of looping. The log names the archive once ("which this session cannot read"; read from
  the start's binding and file list on disk). The next start whose start place is there is an endpoint session.
  The reverse (a predicted unbound start whose real first place is bound) is a cold endpoint session for that run.

  **Publishing `archives.json`:** with this rule a published binding decides every start's mode, so republish it
  only together with bound copies of the archives covering the regions players start in. A binding that covers few
  regions makes every start outside them an endpoint session (cold, nothing shared or baked, all of zoom 13 and
  deeper from the live endpoint), and players whose prediction is in a bound region but who pick an unbound one get
  the short builds above. **Binding an archive is what ends its players' endpoint sessions**: bind the regions
  players start in first.
  Removing an archive from the binding changes no kept item: what was kept from it is the listed release's bytes
  (MD5-checked), under that release's keys.
  **Known gap (pre-existing, not from tq205):** the file list's coverage is in no key. A deeper tile the list does not
  name is made from its parent and kept in the decoded-tile cache (keyed by release) and in plans (keyed by
  `PLANS_FORMAT` and `mapdata.dem_identity`, which hold the release, not the list). If Mapterhorn adds coverage to the
  same release, kept tiles and plans keep the upsampled heights while new ones use the new data. A code-key bump
  does not reach those keys; only `dem.DECODED_VERSION` (in both) does. The fix would be a coverage revision (for
  example a hash of the list's z6 coverage index) in the DEM identity and the decoded cache's folder; it is left
  out of tq205c on purpose (it moves every player's keys: the user's decision).
  **Known gap (pre-existing, tq187; narrowed by tq334):** an endpoint session without a start token (a plain `on`
  value: a tool's or a test's server) still reads the decoded tiles of the pinned release in `dem/decoded/` as hits
  (tq187 only stops writing them), beside tiles it makes from the live endpoint, which may serve another release or
  more coverage than the pinned one, so heights at a seam between the two can disagree. tq334 closes this for a
  tokened session (every launcher start): it reads no decoded mirror (its zoom 13 and deeper tiles are made from raw
  tiles), and every live Mapterhorn answer a build uses is checked against a per-start answer ledger held in the
  server process (`server/demledger.py`, internal env var `BNGE_DEM_LEDGER_KEY`, not a `BNE_*` switch, given to the
  start's workers only: not to companion add-ons, the radio synth or, on Linux and macOS, the browser it opens; on
  Windows the browser opens through `os.startfile` with the server's environment); an answer that differs from the
  first one is never kept, but may show as a step until restart. Raw downloads started ahead of the zoom walk only
  warm the cache; the ledger checks the tile when the walk reads it. It needs the new native module.
- **Size:** about the size of the source archive (331 GiB for release 0.0.13).

### 1 m aerial packs: `aerial/v1/`

- **What:** AVIF 4:4:4 tiles of zooms 14 to 17 (about 1 m per pixel at zoom 17), only from photos whose licence
  allows handing out derived tiles: USDA NAIP (public domain) through Microsoft's Planetary Computer, and the open
  European national orthophotos. Never commercial imagery.
- **Files:** `g<gen>/{z}/{px}/{py}.bngp` (a rebuild is a new generation), and one coverage file per zoom-6 region,
  `cov/<rx>/<ry>.json`, saying which zoom-11 cells (about 15 km across) hold which packs. The coverage files are
  rebuilt from the per-cell records in `_cells/`. The format is in `tools/build_aerial_packs.py`.
- **Built by:** `tools/build_aerial_packs.py`, in two places:
  - the data repo's `aerial` workflow builds the **prebaked set** (metro areas and main road corridors);
  - the [on-demand builder](#the-on-demand-aerial-builder) builds other cells when players ask for them.
- **Size:** a zoom-17 pack is about 0.3 to 0.7 MB; a cell is up to 64 + 21 packs.

### Prebaked world input tiles (BNWT): `bnwt<FORMAT>/<release>/`

- **What:** for each zoom-14 cell, exactly what the client's own Overture Maps reader would produce (`server/bnwt.py`),
  in a lossless format, so a first visit needs a few range reads instead of many large Parquet reads. Four archives:
  `base` (water, land use, infrastructure), `transportation`, `buildings` and `places`. `<release>` is the Overture
  release, `<FORMAT>` the tile codec version (currently `bnwt2`).
- **Files:** per archive, `<name>.c<CONTENT>.index.json` (written **last**: a client only reads an archive through
  its index), a manifest with sizes and SHA-256s, the parts (PMTiles v3, at most 400 MB each), the attribution files,
  with `places` the [texts that go with them](#licence-texts-that-go-with-places), and `_build/` records of the
  finished shards.
- **Built by:** `tools/build_bnwt.py`, from a **pinned** BeamNG.Earth release tag or commit, in the data repo's
  `bnwt` workflow: thousands of shards spread over many jobs, resumable.
- **How often:** monthly (the 26th, after Overture's release), plus by hand.
- **Size:** roughly 200 GB per world release (estimate). Not edge-cached, so every read is an R2 read.
- **Status:** on for players through the switch file's `bnwt` key (`{"enabled": true, "release": ...}`;
  `server/cdn.py` `bnwt_base`) when `BNGE_BNWT_URL` is unset: read only by a server whose Overture release is the key's
  `release`, else the sources as before. `BNGE_BNWT_URL` (a base URL, or `off`) overrides the switch.

### Compact per-cell inputs (CIP): `cip<FORMAT>/<release>/<build>/`

- **What:** architecture v2's per-cell inputs (`server/cip.py`): one file per zoom-14 cell with everything the
  client's map data reads for it, as the client itself would make it: every Overture layer's cell file (the roads
  without OpenStreetMap's road tags since CIP content 2: the client joins them when it decodes the roads, from its run's
  weekly `osmtags/` build, as for every cell), the weekly rail and lane shards' slice the cell's roads read, the 3DEP
  lidar road heights' answers
  (US), OpenStreetMap's fuel and picnic rows; and per build the OurAirports snapshot. Lossless (native codec
  `cip.rs`), so plans, facts and tiles built from it are the ones the sources give. A dense Manhattan cell is about
  1 MB; the 290 cells a cold Manhattan visit reads are about 90 MB (today: ~920 MB of map inputs, 700 MB of it lidar
  point clouds).
- **Files:** `cells.index.json` (the build's inputs: the code-made part a client must match, the weekly data builds it
  pinned; coverage; parts), the parts `cells.pNNN.pmtiles` (PMTiles v3, at most 32 MB each so the edge caches a part
  whole), `airports.csv.gz`, `runways.csv.gz`, `ATTRIBUTION.txt`, with places the
  [texts that go with them](#licence-texts-that-go-with-places), `_build/` records, `pins.json` (the build's pin
  set: every weekly dataset's manifest as it was when the build was planned, written first and never replaced); and
  `cip<FORMAT>/<release>/latest.json` (`{"build": ...}`, written **last**: what clients read first), and
  `cip<FORMAT>/<release>/open/<plan key>.json` (`{"build": ...}`: the build a later run of the same code and switches
  resumes).
- **Built by:** `tools/build_cip.py --world` from a **pinned** BeamNG.Earth release tag or commit, in the data repo's
  `cip` workflow (after `bnwt`: the builder reads Overture through the release's BNWT archives). Every weekly dataset
  is decided once per build (`--write-pins`; its pin set is part of the build id) and every shard reads exactly those
  builds from their build-addressed folders (`--pins`), so a weekly data build landing during the multi-day planet
  build changes nothing; a rerun days later resumes the same build with its stored `pins.json`.
- **How often:** monthly (after the BNWT build), plus by hand.
- **Size:** roughly 250-330 GB per world release (estimate from samples; vector layers only, the rasters stay on
  their sources).
- **Status:** on for players through the switch file's `cip` key (`{"enabled": true, "release": ...}`, optional
  `build`; `server/cdn.py` `cip_build`) when `BNE_V2_CIP` is unset: read only by a server whose Overture release is the
  key's `release` and whose code made the build (`cip.code_inputs`), else the sources as before. `BNE_V2_CIP=on` reads
  it whatever the switch says, `off` never.

#### Optional incremental CIP updates

A client with `CIP_DELTA_ABI = 1` can reconstruct a missing cell from the previous
cached build and one BCD1 patch. A first visit uses the complete archive. Leave
`BNE_V2_CIP` unset to follow the switch. The target needs an explicit build
id. A conflicting `BNE_V2_CIP_BUILD` disables patching. Workers inherit the
selected target when updates are active. The existing release, coverage and
code-input checks still apply.

Build both complete archives first. From a checkout with a rebuilt earthfast
module, run a local trial with a separate staging directory. The box gives
inclusive z14 tile coordinates. The example selects the Baltimore sample.

```sh
python tools/build_cip_updates.py --source /path/to/archive-root \
  --old 2026-11-18.0 4bfd5eeae3886d66 --new 2026-12-16.0 201352aeb0de6437 \
  --box 4696 6234 4716 6254 --out staging
```

The archive root contains `cip1/`. Omitting `--source` reads the tile host.
The builder visits the intersection of both coverages in Hilbert order,
round-trips each retained patch and drops patches saving at most 128 bytes.
It limits the box to 16,384 cells. Use one regional package per switch.

The data repository's **Regional CIP updates** workflow validates the package
on a separate runner. With publication enabled it writes immutable objects at
`cip1/<release>/<build>/delta1/<index SHA-256>/`, parts first and `index.json`
last. Check that HTTP range reads return 206 with the expected bytes on the
tile host before copying the proposed `cip` entry into the reviewed switch.
The workflow never edits `cdn.json` or `latest.json`. Removing `cip.delta`
disables new update sessions. Restore the previous build setting as well to
resume tracking latest. Keep both full builds available through the trial.

The switch's `cip.delta` contains the old `release`, old `build` and the
`sha256` of the exact index bytes. The index includes the two release/build
pairs and rows of `[x,y,part,offset,size,patch_sha256]`. The reader checks the
index (up to 2 MiB) and each range in `p<part>.bin` (32 MiB parts). Contiguous
patches share reads up to 8 MiB. Each patch binds the cell, both builds and
both logical contents. Rust limits each cell to 8 MiB compressed and 32 MiB
decoded, verifies the digests, then produces an independent BCIP cell for
atomic installation. The cache encoder uses Zstandard level 1, with a level 3
retry if the fast frame would exceed the file limit. Files may differ in compression. The trust root is the
existing switch. There is no separate package signature.

Bad pins, absent bases, unsupported modules, broken packages and failed
reconstruction leave the normal full-cell path available. Scheduling, policy
and budget exceptions still propagate. `BNGE_CIP_TRACE=1` logs fetched cells,
successful updates, range bytes, requests and elapsed time per batch. For each successful native reconstruction
it also logs cell coordinates, CPU microseconds on the calling thread and the
patch and restored sizes. The batch byte count excludes archive headers, indices, failed reads and HTTP overhead. Compare
the extra hosted bytes and request latency against repeat-visit savings
before increasing coverage.

### Licence texts that go with places

CDLA-Permissive-2.0 (section 2.1) asks that its text is made available with the shared data, and Foursquare's notice asks
for a copy of the Apache License and the notice's full text. So both builders write `Apache-2.0.txt`,
`CDLA-Permissive-2.0.txt` and `Foursquare-OS-Places-NOTICE.txt` (from `docs/licenses/`; `write_texts` in
`tools/build_bnwt.py`) beside the attribution file of a build that holds places. They are no input of a build's id. The
data repo's `bnwt` and `cip` workflows upload them before the index; `tools/bnwt_ci.py` and `tools/cip_ci.py` there accept
only files they know by name, so a new text needs its name there too. If you host a copy of the places, keep the texts
with it.

### Snow pack: `snowpack/v1/<build>/`

Each GFS cycle covers 36 replayable hours from the UTC analysis hour H0 through H0+35. The forcing
continues through H0+41 so road pre-treatment can see snow six hours ahead at every replayable hour.
The header, manifest and index count only replayable hours. The format allows 1 through 42 replayable
hours and at most 48 forcing records per cell.

The build ID is `YYYYMMDDHH-<sha12>`. Its suffix is the first 12 lowercase hex digits of the SHA-256 of
the shard index bytes. These bytes are the canonical UTF-8 JSON array used for the manifest's `shards`
value, including its brackets, with entries sorted by numeric `(x, y)`. Each entry has keys `sha256`,
`size`, `x`, `y` in that order, a lowercase hex digest, and decimal integers. Use commas and colons
without whitespace and omit the trailing newline.

The publisher writes shards first, then the manifest, and updates the index last. A retry may reuse an
immutable path only for identical bytes. A failed build leaves the previous index in place. The index lists
complete builds oldest first and binds each manifest by size and SHA-256. The planned J5 reader will start
with the index over HTTPS, construct paths from validated IDs and grid coordinates, and verify each
manifest and shard against its parent entry.

The build ID's suffix covers only the shard inventory, not the rest of the manifest (`code_ref`, `inputs`,
`cold_start`, and `hours` for an empty inventory). A publisher that finds an existing `<build>/manifest.json` for
the same build ID therefore reuses that file as it is and indexes its SHA-256, and never writes a second manifest
under the same ID. This is safe because the shards of that build are byte-identical.

Each shard spans 16 × 16 quarter-degree cells. The path is `<x>/<y>.bsp`, with `x = ci // 16` east from
180° W and `y = cj // 16` south from 90° N. A 20-byte little-endian header carries the magic `BSNP`,
format 1, x, y, hour count, H0 in hours since the Unix epoch, and inflated length. One zstd frame follows.
Its declared content size must match the header before decompression. The index is capped at 64 KiB,
the manifest and each shard at 4 MiB apiece, and the inflated body at 16 MiB. The design caps a build at 150 MB.

The body starts with a cell count. Records are unique and sorted by `(cj, ci)`. Each cell header gives its
coordinates, land-corner mean elevation, relief limits, lowest band, row count (up to 40), and regime.
The four parts appear in this order.

| Part | Contents |
|---|---|
| O | IMS observation dates, clear-day date and satellite layer |
| T | Settled pole and equator cover and bins, forest bin and age per elevation row. Hour zero is complete. Later hours list changed rows in ascending order. |
| S | State entering H0 for each row, comprising three ground states, three bin states and ten road states |
| F | Fourteen hourly forcing fields stored field-major as signed 16-bit integers in kernel units, including the local hour from pinned tzdata. Each field holds `hours + 6` values. The final six serve only road lookahead. |

The decoder checks the header against the requested shard and window, cell membership and order, row order,
and physical ranges. Include each land cell with non-default initial road or ground state or with
modeled or observed snow in the window. A cell with bare ground can still carry road ice.
When both IMS dates are present they must be consecutive. Observation freshness is a builder input policy.

The J5 reader replays road state from S and F and passes decoded tables to
`snowcover.spec_for_box`, whose signature uses the table bytes. A cell without cover contributes the
existing empty snow key part. Snow pack data are independent of plans, cell facts, decision archives and
revisit plan keys.

For tq 108, budget about 25 edge-cached shard GETs and 5 MB for a cold place's near and far rings.
The reader prioritizes the anchor shard, typically about 200 kB, and waits up to one second before
continuing the drive anchor. Late shards invalidate the textures that use their tables.

The separate `snowground/v1` dataset supplies the builder with static cell relief and satellite pixel bands
and aspects. It is built once per DEM release and is used only during pack production.

### Signed decision archives: `dec/d<FORMAT>/<vkey>/`

Pre-computed road plans and cell facts for popular places, for exactly one server version. See
[Signed decision archives](#signed-decision-archives) for the layout, the signing and the recommended headers.

### Signed lidar road heights: `lz/lz<FORMAT>/<lkey>/`

For each US map cell with a bridge, exactly what the client's own 3DEP lidar read would produce (its measured deck,
elevated-stretch and approach lines), so a first visit reads a few small blocks instead of the point clouds. See
[Lidar road heights](#lidar-road-heights).

### Weekly data mirror: `data/` and `osmtags/`

- **What:** the weekly datasets the data repo publishes on GitHub Pages (railways, lane tags, highway signs, fuel
  and charging stations, US level crossings, measured roofs and others; see the data repo's README) are also copied
  to the CDN by `tools/mirror_data.py` in the data repo. Each dataset's `manifest.json` on Pages names that copy in its
  `"data"` field; the client reads the files there and falls back to Pages. Reason: players read about 1.15 TB a
  month of these files, far over GitHub Pages' soft limit of 100 GB.
- **Layout:** `data/<dataset>/<key>/<the same paths as on Pages>`, where `<key>` is the build time plus a hash of the
  files. A dataset that did not change is not uploaded again. `manifest.json` is uploaded last and marks a complete
  copy.
- **OSM road tags:** `osmtags/<key>/osmtags-NNN.pmtiles`, OpenStreetMap's road tags (lanes, widths, speed limits,
  surfaces...) from OSM US's Layercake file, in parts of at most 400 MB (about 2.4 GB per build). Only its manifest is
  on Pages.
- **OSM building years:** `osmyears/<key>/osmyears-NNN.pmtiles`, the construction years
  (start_date) of OSM's dated buildings from Layercake's buildings file (`tools/build_osm_building_years.py`, ~17 M
  rows, an estimated 50-60 MB per build; it reads the file's id, type, start_date and bbox columns, ~9 GB). Each
  build's parts are in a folder of their own (`<key>/osmyears-NNN.pmtiles`, the manifest's `"key"`) and never change
  once uploaded: a server keeps reading the build it started on, so keep the last 3 build folders and upload the
  folder before the manifest. The manifest pins each part's size and the SHA-256 of its first 16 KB (header and
  root directory); a part that does not match is not read. Its manifest goes on Pages as `osmyears/manifest.json`;
  the server (`server/osmyears.py`) asks for nothing else until that exists.
- **OSM building colours:** `osmcolours/<key>/osmcolours-NNN.pmtiles`, the mapped
  `building:colour` / `roof:colour` of OSM's buildings and building parts as RGB, read from the planet
  (`tools/build_osm_building_colours.py`, three streamed passes; ~3.5 M rows, an estimated 10-20 MB per build), for
  the colours Overture leaves out (names its colour table lacks: beige, lightgray, DarkGreen, gold ...). The same
  layout, pinning and order as the building years (folder per build, keep the last 3, folder before the manifest);
  its manifest goes on Pages as `osmcolours/manifest.json`, read by `server/osmcolours.py`.
- **How often:** weekly, Fridays 03:17 UTC (a new OpenStreetMap planet appears on Thursdays).
- **Housekeeping:** old `osmtags/<key>/` and `data/` keys are not pruned automatically yet.

## The data repository and its workflows

Most data is built by GitHub Actions in the public repository
**[TecnaGamer/BeamNG.Earth-data](https://github.com/TecnaGamer/BeamNG.Earth-data)**. Its README describes every
dataset; this section explains how the workflows fit together. Read the workflows themselves for the details: each
starts with a comment explaining its inputs.

| workflow | builds | schedule | uploads to |
|---|---|---|---|
| `rail.yml` (named "data") | railways, lane tags, highway signs, stations, US level crossings, OSM road tags; the Pages site | weekly, Fridays 03:17 UTC | GitHub Pages, `data/`, `osmtags/` |
| `tiles.yml` | Sentinel-2 packs | by hand | `s2wc/v1/` |
| `dem.yml` | Mapterhorn packs | by hand | `dem/mapterhorn/<release>/` |
| `aerial.yml` + `aerial-chunk.yml` | the prebaked aerial set | by hand | `aerial/v1/` |
| `bnwt.yml` + `bnwt-shards.yml` | BNWT archives | monthly (26th), or by hand | `bnwt<FORMAT>/<release>/` |

The repository also holds `cdn.json` (the switch file) and `addons.json` (the in-game add-ons list), which players
read raw from GitHub.

### Security design

The bucket token can overwrite what every player downloads, so the workflows are built to keep it away from
complex code:

- **Build jobs hold no secrets.** In the `aerial` and `bnwt` workflows, the jobs that run the builders (Python,
  Pillow, GDAL, DuckDB, the native module, downloaded photos and map data) have no access to the token. They hand
  their output on as workflow artifacts.
- **Upload jobs run almost nothing.** The jobs that hold the token run only a small standard-library checker from the
  data repo itself (`tools/aerial_ci.py`, `tools/bnwt_ci.py`) and `aws-cli`. The checker rejects the whole artifact
  if any file is not what its record says: a pack's header against its path, a part's size and SHA-256 against its
  shard's record.
- **Pinned code.** `bnwt` runs BeamNG.Earth's `tools/build_bnwt.py` at one `code_ref` for the whole run: a release
  tag or a full commit SHA, never a branch (by default the latest published release, never a dev pre-release).
  `aerial` uses a pinned copy of the builder that lives in the data repo.
- **Pinned actions.** Third-party actions in these workflows are pinned by full commit SHA, not by tag.
- **Least privilege.** Workflow permissions are `contents: read`; the R2 token is scoped to the one bucket.
- **Ordered uploads.** Data first, then the record or index that makes it visible, so a client never sees a
  half-uploaded build.

The older `rail.yml`, `tiles.yml` and `dem.yml` workflows run only code that lives in the data repo itself (copies of
the builders, never code fetched from elsewhere in a job with the token), but they still build and upload in the same
job and pin actions by version tag. Moving them to the split design is welcome work.

### Secrets

Set these in the data repo's *Settings > Secrets and variables > Actions*:

| secret | what |
|---|---|
| `R2_ACCOUNT_ID` | the Cloudflare account ID (the workflows build the endpoint `https://<id>.r2.cloudflarestorage.com` from it) |
| `R2_ACCESS_KEY_ID` | the R2 API token's access key ID |
| `R2_SECRET_ACCESS_KEY` | the R2 API token's secret access key |

The token needs **Object Read & Write** on the bucket, plus permission to **list** objects for `bnwt` (and for the
resumable `tiles` and `dem` runs). Never print these values in a workflow; `aws-cli` reads them from the environment.

## The collector service

The collector is a small Rust program, [`native/serverlist`](../native/serverlist), running on the project's own
small always-on Linux box behind a reverse proxy with TLS, at `https://earth.tgforever.net`. It handles:

| endpoint | what |
|---|---|
| `POST /announce`, `GET /servers` | the BeamMP server list shown in the game's BeamNG.Earth tab. A server can only list itself: the address is the one the request comes from. Kept in memory only. |
| `POST /telemetry` | the anonymous usage and performance reports ([TELEMETRY.md](../TELEMETRY.md)), added to totals; individual reports are not kept |
| `GET /players`, `/performance`, `/stats...` | the public statistics pages, built from those totals |
| `POST /report` | player reports sent from the in-game reporter. **Private** and **rate-limited** (TELEMETRY.md, "Reports you send") |
| `POST /aerial/request`, `GET /aerial/status` | the front door for [on-demand aerial builds](#the-on-demand-aerial-builder) |

The collector never holds bucket credentials. It looks up a country for each connection from DB-IP's free table and
then drops the address; addresses are used only in memory, for rate limits.

To run one, see [hosting/README.md](../hosting/README.md): build it, deploy it with `hosting/deploy_serverlist.sh`,
and put a TLS reverse proxy in front.

## The on-demand aerial builder

The prebaked aerial set covers metro areas and main roads. Everywhere else in the areas with open photos, the first
player who drives there can ask for the place to be built, so the next visit (theirs or anyone's) loads faster:

1. The client checks the region's coverage file. If the cell is not built, it sends
   `POST /aerial/request {"v": 1, "cell": [x, y]}` (only with the player's usage statistics switched on; at most
   once per cell every 6 hours per machine and at most 6 cells an hour). Meanwhile, the live photo sources draw the place.
2. The collector checks the cell is inside an area with open photos, removes duplicates, applies its limits (12 new
   cells an hour and 40 a day per address, 600 a day in all, 3,000 waiting) and writes an empty file
   `queue/<x>_<y>` into a spool folder.
3. The builder service, on the same box, takes the oldest cell, builds it with `tools/build_aerial_packs.py`, uploads
   the packs, then the cell's record, then the region's new coverage file, and moves the entry to `done/` (or `none/`
   when there are no open photos there).
4. The client reads the coverage file again (every 10 minutes, sooner while it waits for a build) and switches to
   the packs.

The builder is a pinned copy of a few files from one commit, wrapped by
[`hosting/aerial-builder/run.py`](../hosting/aerial-builder/run.py), which adds the credentials mapping, a disk guard
and crash recovery. It is the only process on the box that holds the bucket credentials (`r2.env`, mode 600; names
in [`hosting/r2.env.example`](../hosting/r2.env.example)). A systemd path unit starts it only once that file exists.
Setup steps: [hosting/README.md](../hosting/README.md).

## Signed decision archives

**What they are.** On a first visit, the client spends much of its time planning roads (grading, junctions) and
computing per-cell facts. These results depend only on the server version and the map data, so the project's builder
can compute them once for popular places and publish them (`server/decisions.py`, `tools/build_decisions.py`,
`native/earthfast/src/decisions.rs`). The client downloads a block instead of planning it, and plans it itself on any
miss, version mismatch, bad signature or network error.

**What they serve today (tq557 D3, iso-A).** Nothing that reaches a player. The archive is live in shipped builds:
the public switch file (`cdn.json`) has `decisions.enabled` true (and `request` false), and it is meant to stay on.
What this release changes is the client: `decisions.SCOPE` is `"none"`, so road plans are never taken from an archive
and no facts item is used either (none is asked for; each question is counted `ineligible.none`); every plan and fact
is made here. The "island" scope (a facts item only for a cell whose ring 1 is all join-free marker cells, no road
row and no rail row: mostly coasts, lakes and remote valleys) stays in the code, reached by tests' override only; the
builder's client check prints `island: n of m facts items`, the most such a scope could serve. The revisit keys
(plans, cell facts) still carry a namespace (`revisit.namespace`): `("dec", DEC_EPOCH)` while the switch is on,
`("decseen", DEC_EPOCH)` on a cache that has had it on (a `decisions/` folder) and is now off, `()` on one that never
had it; earthd exports it to its workers as `BNGE_DEC_NS` (`off` for `()`, which keys the terrain blocks and place
notes as unset, `blockcache._ENV_UNSET_AT`). `BNGE_DEC_STATS=1` logs the archive's counters at each process's exit.

**One-time re-plan (tq557 iso-F).** Releases from v1.11.4-beta took archive answers and kept what they made from
them under the ordinary keys, so one salt, `revisit.ISO_EPOCH` (folder / tag `iso<n>`), moves every store that may
hold such a product, and this release ignores every entry written before it: the revisit keys (format markers end in
`:iso<n>`), stale generations, terrain blocks and place notes, vegetation cells, RoadZ lidar files
(`<dem>/iso<n>/...`), session gap decisions and partial EPT reads (`eptparts/<cell>/iso<n>/`: a cell measured whole
removes only that folder, never a release before's partial reads), run-local plans (`plans/<run>/r10/iso<n>/`) and
the BeamMP sharing code (`mpshare.plans_code`). The new code deletes none of the old entries (it only removes this epoch's own partial EPT reads); they should age out with the cache's own pruning. What a player should notice
is the one re-plan of each place visited before (a slower first revisit; in the US it also re-reads the 3DEP lidar nodes of that place, up to about 50 MB a cell, and a failed read falls back to the road inference) and BeamMP plan sharing starting over: plans
a receiver imported before and upload markers left from before match no new request, and a BeamMP server running the
share helper (`server/sharehelper.py`) must run the same release's helper as its players, or its stored plans match
no one. Bumping `ISO_EPOCH` is another one-time re-plan for everyone.

**Layout** (under `BNGE_DECISIONS_URL`, by default `https://tiles.tgforever.net/dec`):

```
d<FORMAT>/<vkey>/manifest.bngm          signed: the version key's document and the list of blocks with their names
d<FORMAT>/<vkey>/12/<x>/<y>.<h>.bngd    one zoom-12 block (4 x 4 cells, about 8 km across), signed; <h> is the
                                        start of the file's SHA-256, so a rebuilt block is a new file name
```

`<vkey>` is a SHA-256 of everything that changes the output besides the place: the plan and fact formats, the build
switches and the map data versions. It does not change with every release: a release that leaves those inputs alone
keeps the same `<vkey>`, so its archives still match. `FACTS_FORMAT` (`server/roads.py`) is bumped in the same commit
as any change to the road items the server stores, which gives a new `<vkey>`; a player only matches archives built
for exactly their formats, switches and data versions.

The weekly datasets (OSM rail tags, lane tags and stations from the data repo) are **not** part of `<vkey>`.
Instead, each item's key ends in a digest of what the cells round it read of the rail and lane tags. The block also
holds those cells' OSM way ids, so the client works out the same digest from its own weekly files, without the map
data. A new weekly build then misses only the cells whose tags changed, and building the places again replaces exactly
those items.

**Why signed.** These archives replace computation on the player's machine, so a client must be sure the project
made them. Each block and manifest carries an ed25519 signature, checked whole before anything in it is used. Only
the project's builder makes them; nothing a player's machine produced is ever served.

**The key.** The signing key is created on the builder box and **never leaves it**. Its public key is compiled into
the client (`TRUSTED` in `native/earthfast/src/decisions.rs`):

```
33255e3e9e9182e0edcf1d528f347b520ae6fd17e7eb9f145349fc2b97aee57e
```

**Make your own key** (if you build your own archives):

```sh
# with the repo's native module built: writes a 32-byte seed (hex) with mode 600, prints the public key (hex)
python3 tools/build_decisions.py make-test-key ~/bnge-builder/decisions-signing.key

# or with OpenSSL: the seed and the public key as hex
openssl genpkey -algorithm ed25519 -out key.pem
openssl pkey -in key.pem -outform DER | tail -c 32 | xxd -p -c 32 > decisions-signing.key   # the seed
openssl pkey -in key.pem -pubout -outform DER | tail -c 32 | xxd -p -c 32                   # the public key
chmod 600 decisions-signing.key key.pem
```

Then either set `BNGE_DECISIONS_PUBKEY=<public key hex>` on the clients (a comma-separated list; it **replaces** the
compiled keys), or put your key into `TRUSTED` and build the native module yourself. Never commit or share the seed.

**Build and publish.** [`hosting/decisions-builder/run.py`](../hosting/decisions-builder/run.py) wraps
`tools/build_decisions.py` in runs and generations (its docstring has the layout and the exit codes):

- `run.py build --config release.json` makes a run folder (`runs/<run_id>/`: the config's and places' bytes, the
  pins of one seeded session, `inventory.json` written by tmp + fsync + rename). It then runs every job in a new
  attempt folder (`tmp/<job>.<uuid>`, never reused). A job counts only when its `job.json` is the inventory's and its
  blocks verify; it is then copied to `jobs/<job>` and renamed into place. After the jobs come the disk guard,
  `assemble` and `client-check`. The result is a generation `gen/<vkey>/<gen_id>/` (fsynced, then one rename).
  `build --run RUN [--accept F]` resumes a run from its own folder only: it runs new attempts of the missing jobs and
  then assembles again. A run without `inventory.json` cannot be resumed (exit 2: start a new run).
- A generation counts as checked only when `gen/<vkey>/.checked/<gen_id>.json` records that its `client-check`
  passed. That record holds the gen_id, the manifest and `taken.json` hashes, and the per-job counts of `gen.json`.
  `publish` refuses a generation without a matching record. This happens after a crash or kill between the
  generation's rename and the end of its check, or after a failed check. **Recovery:** run `run.py build --run RUN`
  for that generation's run. It assembles again and runs `client-check`, which writes the record. Then publish the
  generation it prints. Do not write or copy a `.checked` record by hand.
- The parent is the local generation whose manifest is the remote's. If none has it, exit 7 (foreign). If several
  have it with another config, exit 7 (ambiguous). If the remote has no manifest, there is no parent.
- `run.py publish --gen DIR` is the only step that writes to R2. It checks the generation, then runs a preflight
  before any upload: the aws CLI must list `--if-match` and `--if-none-match`, and on `dec/_cas/probe` both
  `--if-none-match '*'` (repeated) and `--if-match '"0000"'` must answer 412. Otherwise it exits 2. It then reads
  the remote manifest. If that manifest is neither the generation's parent nor the generation itself, it exits 7
  (stale: `build --run RUN` re-assembles). Otherwise it syncs and lists the blocks and puts the manifest **only
  conditionally**: `--if-match <ETag>`, or `--if-none-match '*'` when absent. It then reads the manifest back. A lost
  answer is decided by that read, and the same conditional put is retried (at most 3 times). Last, it reads the
  public URL once: only a correct 200 allows the `cdn.json` flip. Nothing is ever removed from R2.
- `run.py all --config F` = `build`, then `publish` of that generation. `run.py status` reads the folders only.
  `run.py --scratch DIR build ...` keeps everything under DIR with `DIR/test.key`, and its `publish` exits 2.

The unit `hosting/systemd/bnge-decisions-builder.service` has no timer; start it after each release and after each
weekly data build. It runs `all --config %h/bnge-builder/decisions/release.json` (the old `all --places-file` line
exits 2): write the release config there first (`run.py probe --config F` prints the vkey for its `expect_vkey`).

The builder needs a full server checkout at the release commit (with its native module), its own cache (10 to 15 GB)
and many CPU hours: a block is 1 to 3.5 minutes at 4 processes once its area is cached (7 minutes cold), and
`@top:200` at the default 6 km squares is about 7,200 km2. A dense city block is 1 to 6 MB. Run it at low priority,
like the aerial builder. It downloads map data from the same open sources a player would, so keep it within their
rate limits.

**Cache headers.** A block file never changes: a rebuild writes a new name, and the manifest names the current file of
each block. So blocks are `immutable` with a long lifetime, and only the manifest is `no-cache`; no edge purge is ever
needed. Nothing is removed from the bucket: a block a newer manifest no longer names stays, so a client that still
holds the previous manifest finds its blocks. Local generations (`gen/`) and runs (`runs/`) are never removed by code
either (`run.py status` prints their sizes). The collector does not yet have an endpoint for requesting missing blocks (TELEMETRY.md, section 8),
so keep `"request": false` in the switch file.

## Lidar road heights

**What they are.** In the US the client measures bridge decks and their approaches in the USGS 3DEP point clouds
(`server/roadz.py`). A cold Manhattan visit downloaded 698 MB in 2,538 requests for that (54 % of all its bytes), and
kept about 2 MB of answers. The answers arrived after the first road plans, so every near cell was planned twice.
The builder measures popular places once with the same code (`tools/build_lidarz.py`) and publishes the answers per
map cell (`server/lidarz.py`, `native/earthfast/src/lidarz.rs`). The 12 cells round a Manhattan teleport point are
4 blocks, 0.59 MB, where the builder read 114 MB of point clouds in 250 requests for them.

**Same result, or no result.** A client uses a cell's record only when it would have measured exactly the same thing.
Otherwise it reads the lidar itself, as before. A record's key holds a digest of the cell's inputs: its bridge and
approach lines from the client's own map, their widths, and the 3DEP datasets to read. The record also holds every
point where the builder's measuring read our DEM (the datum's ground points beside the road, the deck ends, the
stations of the stretches and approaches) and a digest of the heights it read; the client reads its own DEM at the
same points and compares. Another map release or DEM changes only the cells it touches. A cell taken from the CDN
keeps its record inside its own cache file (`roadz/.../<y>.npz`, so eviction cannot part them) and is checked again
each time a process reads it from disk; when the map, the DEM or the lkey no longer agree, or the switch is off, the
cell is made again. The version key (`<lkey>`) holds the measuring rules: `roadz.VERSION`, the
kernels' versions and every constant the measuring reads. It does not hold the server release, so a build stays
valid across updates until those rules change.

**Layout** (under `BNGE_LIDARZ_URL`, by default `https://tiles.tgforever.net/lz`):

```
lz<FORMAT>/<lkey>/manifest.bnlm         signed: the lkey's document and the list of blocks
lz<FORMAT>/<lkey>/12/<x>/<y>.<h>.bnlz   one z12 block's cell records (4 x 4 cells), signed; <h> the file's hash
```

**Signing.** These files use the decision archives' format, key and checks (`decisions.rs`, domain `lidarz`). Their
magics (`BNLZ` / `BNLM`) are inside the signed bytes, so a decision block never verifies as a lidar block or the other
way round. `BNGE_DECISIONS_PUBKEY` replaces the accepted keys for both.

**Build and upload** (on the builder box; `run.py` maps the credentials, the build reads the key only through
`--key`):

```sh
python3 hosting/decisions-builder/run.py --product lidarz build --places-file places.txt --procs 2
python3 hosting/decisions-builder/run.py --product lidarz upload     # through the unit's EnvironmentFile
```

By hand, the same as the decision archives with these names:

```sh
python3 tools/build_lidarz.py build --places "manhattan" --cache ~/bnge-builder/decisions-cache \
    --out ~/bnge-builder/dec-out --key ~/bnge-builder/decisions-signing.key --procs 2
aws s3 sync <out>/lz2/<lkey>/12 s3://<bucket>/lz/lz2/<lkey>/12 --exclude "*" --include "*.bnlz" \
    --endpoint-url "$R2_ENDPOINT" --content-type application/octet-stream \
    --cache-control "public, max-age=31536000, immutable"
aws s3 cp <out>/lz2/<lkey>/manifest.bnlm s3://<bucket>/lz/lz2/<lkey>/manifest.bnlm \
    --endpoint-url "$R2_ENDPOINT" --content-type application/octet-stream --cache-control "no-cache"
```

A cell is measured once per lkey and set of inputs. The records are kept in `<cache>/lidarz_work/`, so building the
same places again after a map release reads the point clouds only for the cells whose bridges changed. A Manhattan
cell reads up to about 50 MB of point clouds from the 3DEP bucket on AWS, as a player's server would. Turn it on
with `{"lidarz": {"enabled": true}}` in the switch file once the place's blocks are uploaded.

## Client settings (environment variables)

These are read by the BeamNG.Earth server on the player's PC (`server/`). Set them in the environment that starts the
launcher or `run_server.sh` / `run_server.bat`. With the launcher you can also pass them to the server alone as
`BNGE_SERVER_ENV="NAME=value NAME2=value2"`.

### The CDN

| variable | default | what it does |
|---|---|---|
| `BNGE_CDN_BASE` | `https://tiles.tgforever.net` | the tile host: Sentinel-2 packs (`/s2wc/v1`), Mapterhorn packs (`/dem/mapterhorn`), and the default base of the aerial packs and decision archives. The client's rate-limit policy for the CDN follows this host. |
| `BNGE_CDN_SWITCH` | the data repo's `cdn.json` (raw GitHub URL) | where the [switch file](#the-switch-file-cdnjson) is read from |
| `BNGE_AERIAL_BASE` | `<BNGE_CDN_BASE>/aerial/v1` | the aerial packs and coverage files |
| `BNGE_AERIAL` | the switch file | `on` / `off`: use the aerial packs whatever the switch says |
| `BNGE_AERIAL_REQUEST_URL` | `https://earth.tgforever.net/aerial/request` | where to ask for on-demand aerial builds; `off` never asks |
| `BNGE_DEM_CDN` | the switch file | a Mapterhorn release to read from the CDN (e.g. `0.0.13`), or `off` |
| `BNGE_S2_MAX_ZOOM`, `BNGE_S2_MAX_LAT` | the switch file | the Sentinel-2 packs' finest zoom (12 to 14) and per-zoom latitude limits (`14:50`); normally set from the switch |
| `BNGE_BNWT_URL` | the switch file | `off`, or where the BNWT archives are: `https://...`, `file://...` or a folder. Set it to `https://tiles.tgforever.net` to use the project's. |
| `BNE_V2_CIP` | the switch file | `on` / `off` whatever the switch says; `on`: read the [compact per-cell inputs](#compact-per-cell-inputs-cip-cipformatreleasebuild) first; every cell or section a build lacks comes from its source as before |
| `BNE_V2_CIP_URL`, `BNE_V2_CIP_BUILD` | `<BNGE_CDN_BASE>`; `latest.json`'s | where the CIP builds are (`https://...`, `file://...` or a folder) and which build |
| `BNGE_DECISIONS` | the switch file | `on` / `off`: use the decision archives whatever the switch says |
| `BNGE_DECISIONS_URL` | `<BNGE_CDN_BASE>/dec` | where the decision archives are |
| `BNGE_DECISIONS_PUBKEY` | the compiled `TRUSTED` keys | ed25519 public keys (hex, comma-separated) to accept **instead of** the compiled ones |
| `BNGE_DECISIONS_REQUEST`, `BNGE_DECISIONS_REQUEST_URL` | off; `https://earth.tgforever.net/decisions/request` | ask for missing decision blocks (not deployed yet) |
| `BNGE_LIDARZ` | the switch file | `on` / `off`: use the lidar road heights whatever the switch says |
| `BNGE_LIDARZ_URL` | `<BNGE_CDN_BASE>/lz` | where the lidar road heights are |
| `BNGE_LIDARZ_WAIT` | `6` | seconds a road planning process waits for a cell's record before it plans without the lidar (the server reads it meanwhile, and the cell is planned again when it is in) |

### Other hosted data and services

| variable | default | what it does |
|---|---|---|
| `BNE_DATA_PAGES` | `https://tecnagamer.github.io/BeamNG.Earth-data` | the weekly datasets' manifests (each names its CDN copy in `"data"`) |
| `BNE_OSMTAGS_BASE` | `<BNE_DATA_PAGES>/osmtags` | the OSM road tags manifest's folder (a staged build) |
| `BNE_NYC_MASSING_URL`, `BNE_NYC_TANKS_URL` | the data repo's Pages | New York building massing and rooftop tanks |
| `BNE_TELEMETRY_URL` | `https://earth.tgforever.net/telemetry` | where anonymous telemetry goes (`BNE_TELEMETRY=off` sends nothing) |
| `BNGE_SERVER_LIST_URL` | `https://earth.tgforever.net/servers` | the BeamMP server list shown in the game; a custom host gets the server-list rate limits unless it already has a network policy |
| `BNGE_REPORT_URL` | `https://earth.tgforever.net/report` | where in-game reports go |

The collector's own settings are listed in [hosting/README.md](../hosting/README.md).

## Run your own CDN, step by step

You can mirror any subset of the datasets. Whatever you leave out falls back to the original sources (or to the
project's CDN, if you keep `BNGE_CDN_BASE` pointing there and override only some bases).

### 1. Create the bucket and domain

1. In Cloudflare, create an R2 bucket.
2. Connect a custom domain to it (*R2 > your bucket > Settings > Custom Domains*), for example
   `tiles.example.org`. The domain's zone must be on Cloudflare.
3. Create an R2 API token: **Object Read & Write**, this bucket only, plus **list** if you will run `bnwt`. Note the
   access key ID, the secret and your account ID; store them only in a password manager and in the places below.
4. Add the [cache rule](#the-cloudflare-cache-rule), with your host name.

Any S3-compatible storage with an HTTPS front that supports range requests also works; R2 is what the project uses
because it has no egress fees.

### 2. Point a build at your bucket

**With GitHub Actions (recommended):**

1. Fork [TecnaGamer/BeamNG.Earth-data](https://github.com/TecnaGamer/BeamNG.Earth-data).
2. In the fork, replace the bucket name `bnge-tiles` and the host `tiles.tgforever.net` with yours. They appear in
   the workflows (`BUCKET:` and the `s3://` paths) and in `tools/mirror_data.py` (`BUCKET`, `PUBLIC`).
3. Add the three secrets (`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`) to the fork.
4. Run the workflows you want from the *Actions* tab. Start with a dry run where the workflow offers one
   (`aerial`, `bnwt`), or a small region (`tiles` with one `x,y`, `dem` with `only`). Large builds are resumable: run
   the workflow again with the same inputs and it continues.
5. Edit `cdn.json` in your fork to switch on what you have built.

**By hand (a small area, or a private group):** run the builders locally and upload the output folder. For example,
the Sentinel-2 packs of one zoom-5 region:

```sh
python3 tools/build_s2_packs.py out/s2wc --zoom 12 --z5 16 10
aws s3 cp out/s2wc s3://<bucket>/s2wc/v1 --recursive --endpoint-url "https://<account id>.r2.cloudflarestorage.com" \
    --content-type application/octet-stream --cache-control "public, max-age=2592000, immutable"
```

Use the same paths and `Cache-Control` headers as in the [table above](#overview). Upload data before the files that
point at it (packs before coverage files, parts before indexes, blocks before manifests).

For a quick local test there is no need for a bucket at all: `BNGE_BNWT_URL` takes a plain folder, and
`tools/aerial_mock.py` serves aerial packs and the request endpoint on `127.0.0.1`.

### 3. Point a client at your base

On each player's PC (or in your launcher script):

```sh
export BNGE_CDN_BASE=https://tiles.example.org              # Sentinel-2, Mapterhorn, and the default for the next two
export BNGE_CDN_SWITCH=https://raw.githubusercontent.com/<you>/BeamNG.Earth-data/main/cdn.json
export BNGE_BNWT_URL=https://tiles.example.org              # only if you built BNWT
export BNE_DATA_PAGES=https://<you>.github.io/BeamNG.Earth-data   # only if your fork publishes the weekly data
# optional: your own collector
export BNGE_AERIAL_REQUEST_URL=https://collector.example.org/aerial/request    # or "off"
export BNE_TELEMETRY_URL=https://collector.example.org/telemetry
export BNGE_REPORT_URL=https://collector.example.org/report
export BNGE_SERVER_LIST_URL=https://collector.example.org/servers
# only if you sign your own decision archives
export BNGE_DECISIONS_PUBKEY=<your public key hex>
```

On Windows, use `set NAME=value` in the window that starts the launcher, or `BNGE_SERVER_ENV`.

Check that it works: at start, the server's log names each CDN dataset it turned on and the base it reads from (lines
starting with `cdn:`).

### 4. Optional: run the services

If you want on-demand aerial builds or your own server list and statistics, set up the
[collector](#the-collector-service) and the [aerial builder](#the-on-demand-aerial-builder) on a small Linux box,
following [hosting/README.md](../hosting/README.md).

## Costs

R2's list prices at the time of writing (check [Cloudflare's pricing page](https://developers.cloudflare.com/r2/pricing/)
for current ones):

| | price | free each month |
|---|---|---|
| storage | $0.015 per GB-month | 10 GB-month |
| Class A operations (writes, lists) | $4.50 per million | 1 million |
| Class B operations (reads) | $0.36 per million | 10 million |
| egress (downloads) | free | |

What that means for this setup:

- **Storage is the main fixed cost.** Rough sizes: Sentinel-2 zoom 13 about 83 GB, Mapterhorn z0-12 about 330 GiB,
  BNWT about 200 GB per release (estimate), OSM road tags about 2.4 GB per weekly build, aerial packs growing with
  coverage. Prune old releases and weekly keys you no longer serve.
- **Edge cache hits cost nothing.** Only cache misses reach R2 as Class B reads. Packs (64 tiles per request) keep
  the request count low, and the long `Cache-Control` times keep the hit rate high.
- **BNWT reads are never cached**, so each range read is a Class B operation. Watch these if you turn BNWT on for
  many players.
- **Uploads are Class A operations.** Many small files cost more than a few big ones; that is another reason for
  packs.
- **There is no spending cap on R2.** Watch the bucket's metrics in the dashboard, and use the switch file to turn a
  dataset off if its request count runs away.

The collector and builder run on one small box; GitHub Actions minutes are free for public repositories.

## Contributing and suggesting changes

- **Client side** (how the server reads the CDN, fallbacks, rate limits): this repository. Start with `server/cdn.py`,
  `server/aerialpacks.py`, `server/bnwt.py`, `server/decisions.py`, `server/dem.py` (`MT_CDN_*`), `server/imagery.py`
  (`bngs2`, `bngaer`) and `server/netfetch.py` (the host policies).
- **Builders:** `tools/build_s2_packs.py`, `tools/build_mt_packs.py`, `tools/build_aerial_packs.py`,
  `tools/aerial_ondemand.py`, `tools/build_bnwt.py`, `tools/build_decisions.py`. Run the tests with
  `tools/run_tests.py`.
- **Workflows, the switch file and the weekly data:**
  [TecnaGamer/BeamNG.Earth-data](https://github.com/TecnaGamer/BeamNG.Earth-data). Pull requests to the data repo
  are reviewed with extra care, because its jobs hold the bucket token: keep new code out of jobs with secrets, pin
  actions by SHA, and use only the standard library in upload jobs.
- **The collector:** `native/serverlist`. Changes to what it receives or stores must update
  [TELEMETRY.md](../TELEMETRY.md) first.
- **Deployment files:** [hosting/](../hosting/README.md).

Open an issue on GitHub or ask on Discord to suggest a change, report a broken file on the CDN, or propose a new
dataset. Good proposals say what the data is, its licence (it must allow redistribution), how big it is, how often it
changes, and what the client gains.

Never post secrets (tokens, account IDs, signing keys) in an issue, a pull request or a log. If you think one has
leaked, say so privately on Discord so it can be revoked.
