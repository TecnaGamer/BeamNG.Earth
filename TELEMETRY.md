# Telemetry: what BeamNG.Earth collects, and why

BeamNG.Earth sends small anonymous reports so we can see how many people play, keep the free map services it uses
from being overloaded, and find what makes the game slow or crash on real players' machines. This page lists every
field, why we want it, and how you choose what is sent.

**Nothing in a report says who you are or where you are in the world.** No name, account, e-mail, IP address,
coordinates, place names, routes or map tiles are ever sent or stored.

## Your choice, before anything is sent

**Nothing is sent until you have chosen.** The first time you start BeamNG.Earth (and again whenever we want to send a
new kind of data) the welcome screen asks, with three switches:

| switch | what it covers |
|---|---|
| **Usage statistics** | the main switch: the basic player statistics (section 1). Off: **nothing at all** is sent, whatever the two switches under it say. |
| ↳ **Performance data** | the performance, world-generation, system and error data (sections 2-5) |
| ↳ **Network load** | the per-map-service request counts (section 6) |

How the boxes start depends on the privacy rules where you are. BeamNG.Earth decides that **on your own computer,
from its time zone setting** (on Windows also its region setting, because Windows names the US's and Canada's time
zones alike; the stricter of the two is used). It asks no server, and neither setting is sent anywhere.

| where (by time zone) | boxes start |
|---|---|
| the EU, Iceland, Liechtenstein, Norway, the rest of Europe, China, Russia, India, UTC or a time zone that cannot be placed | **nothing ticked**: you tick what you want to send |
| the UK, Canada, Brazil, Turkey, South Korea | usage statistics and network load ticked, **performance data not** |
| everywhere else (for example the US, Japan, Australia, Switzerland) | all ticked |

Wherever you are, you see the switches and choose before playing, and you can change them any time in BeamNG.Earth
settings (Interface). The switches are read before every report, so a change applies from the next one. Telemetry is
also off when the app runs with `--offline`, with the environment variable `BNE_TELEMETRY=off`, and it never runs
during automated tests.

In Russia no install id is kept: each session uses a new random one, so sessions cannot be linked to each other.

## How it is sent

Every 5 minutes the BeamNG.Earth app (the companion server on your computer, not the game) sends one HTTPS report to
`earth.tgforever.net/telemetry`, a server run by the BeamNG.Earth project. A report that cannot be sent is dropped;
nothing is queued up on disk. A report is about 2 KB; with everything on, that is roughly 30 KB an hour.

## 1. Basic player statistics (main switch)

| field | example | why |
|---|---|---|
| install id | 32 random hex characters | to count players online without knowing who they are. It is made from random numbers when the app first runs (file `telemetry_id` in the cache folder); it contains nothing about you or your computer. Delete the file and you get a new one. |
| app version | `1.8.2-beta` | how many players are on each version, whether an update reached people |
| operating system | `windows` / `linux` / `deck` / `macos` | which platforms to test on |
| game running | yes / no | players actually in the game vs app open |
| BeamMP | yes / no | how many play multiplayer |

**Country**: the collector looks up the country from the connection's IP address **and then throws the address
away**. Countries are shown publicly only when at least 5 players are online from them.

## 2. System and settings (Performance data)

Sent once per session, and again only when something changes.

| field | example | why |
|---|---|---|
| CPU model, cores, threads | `AMD Ryzen 5 3600`, 6, 12 | which processors struggle with world generation |
| GPU model, VRAM (rounded) | `NVIDIA GeForce RTX 3060`, 12 GB | which graphics cards hitch or run out of memory |
| system RAM (rounded) | 32 GB | memory limits: the server's caches are sized from it |
| operating system, window system | linux, wayland | driver and platform problems |
| screen class and refresh (rounded) | 1440p, 144 Hz | performance depends heavily on resolution |
| graphics API | DX11 / DX12 / Vulkan | driver-specific problems |
| game version | `0.40.5` | engine changes between updates |
| game graphics settings | preset, mesh, textures, terrain, lighting, shadows, anisotropic, AA, vsync, depth of field, SSAO, motion blur, reflections, grass, display mode | to compare like with like |
| BeamNG.Earth settings | quality preset, trees and their distance, ground cover, grass distance, rocks, night lights, distant traffic, view distance, terrain detail, building distance, ground photo size, object detail, roads, clouds, sky mode, map style, frame pacing, full-priority loading, ground (generated or aerial photos) | which of our options cost the most |
| other mods (rounded) | 0, 1, 2-4, 5-9, ... | other mods can slow the game too |
| engine patches | grass, ground textures, terrain swaps, game speed: each `on`, `off`, `failed` or `none` | a game update that stops a patch from applying shows at once |

Amounts are rounded into steps, so they describe a class of machine rather than one machine. Only the settings named
here are read; nothing else from your game folder.

## 3. Scene complexity, instead of location (Performance data)

We never send where you are. To know how demanding the scene was, a report says what kind of place it was:

| field | example | why |
|---|---|---|
| scene | seconds of the 5 minutes by how many buildings were loaded around you: none / rural / town / urban / dense | a city costs far more than a field |
| what was loaded (rounded) | road tiles, buildings, far buildings, trees, far tiles, traffic cars, parked cars, lit lamps | what the game had to draw |
| how you moved | seconds stopped and in speed bands (under 30, 30-60, 60-100, 100-150, over 150 mph), seconds with the 3D map open | high speed is where world generation falls behind |
| teleports | how many | each teleport loads a new place |
| session length | how long the game had been running, as one of: under 30 min / 30-60 min / 1-2 h / 2-4 h / over 4 h | to see whether long sessions get slower |
| time since a teleport | seconds and hitches in steps: under 10 s / 10-30 s / 30 s-2 min / later | whether the stutter comes with loading a new place |
| idle | seconds and hitches while the car has not moved and the camera has not changed for 2 minutes (away from the keyboard) | a game left running is not how it plays |

## 4. Performance and world-generation speed (Performance data)

Over each 5 minutes:

| field | example | why |
|---|---|---|
| frame times | how many frames fell into fixed steps (gives average fps, 1% low, 95th / 99th percentile); frames while the game is paused or in the background are left out | how smooth the game was |
| this window's own lows | the median, 99th and 99.9th percentile frame time of the 5 minutes (one number each, rounded to 0.25 ms) and how many frames took over 2x and 4x the median | a true 1% low per window, so one slow machine does not set everyone's figure |
| the same per speed band | the steps for town speeds vs the highway | so fast driving is not hidden in an average |
| hitches | how many frames over 50 / 100 / 250 / 1000 ms (and how many of those while loading after a teleport, and per speed band), and for the slow ones the name of the part that took longest (a BeamNG.Earth part such as `roads`, or an engine subsystem such as `RenderShadows`, or "outside" both), the frames over 1 s counted apart | which part to fix first |
| what was going on in slow frames | counts by fixed names only: ground block swap, collision rebuild, far tiles imported or retextured, roads built, distant traffic, trees placed or new tree shapes, server messages handled, a vehicle spawned or removed, the catch-up boost, the map or a menu open, the world origin moving, a Lua garbage sweep, loading after a teleport, the car held for the ground | which of our jobs makes the stutter |
| fps drops | how many, how long, the lowest (rounded) | stutter you notice |
| memory (rounded) | the game's Lua memory and its garbage per minute; the game's own memory (the most in the 5 minutes), the computer's free memory (the least), the graphics memory in use (the most); the BeamNG.Earth server's memory, its limit (the Max RAM for BeamNG.Earth setting: Auto or the amount chosen, rounded) and its memory tier, and how many worker processes it runs | running out of memory on 16 GB machines and the Steam Deck; long sessions filling the graphics memory |
| terrain blocks | how long each new ground block was waited for, in steps | whether the world keeps up with you |
| keeping up | seconds held at the edge of the ground, seconds held until the ground loads, seconds loading after a teleport, how many times and how long the server borrowed extra CPU cores | the "world can't keep up" problem |
| road tiles | how many were waiting (rounded) | roads appearing late |
| server load | CPU cores the server used (rounded) | how hard BeamNG.Earth works your PC |

## 5. Error fingerprints (Performance data)

| field | example | why |
|---|---|---|
| server errors | a short code made from the error's type and the line of our code it came from (`a3f9c2e1`), how many times, and the error's type and number (`OSError:28`, "disk full") | which bugs players actually hit, so we fix those first; the number tells a full disk from a file in use |

A fingerprint is a hash: it contains **no error message text, no file paths, no user names and no list of your
other mods**. It only lets us count how often the same bug happens.

Everything in sections 2-5 is checked by the app before it can leave your computer: only the fields named on this page,
only numbers (and in section 2 short model names and settings values), so no position, path or free text can slip in.

## 6. Network load (Network load switch)

| field | example | why |
|---|---|---|
| requests per map service | `basemap.nationalmap.gov`: 88 requests, 2.8 MB, 0 errors, 0 rate-limited | BeamNG.Earth downloads from free public services (map data, elevation, photos). These counts show us whether we are putting too much load on any of them, so we can cache or slow down before a service blocks everyone. |
| elevation tile reads by part of the app | `mapterhorn:grading:16:net`: 12 (the elevation service, the part of BeamNG.Earth that asked, the zoom level, and whether the tile came from your disk, another of the app's processes, the project's tile host or the service itself). `mapterhorn:standin` counts uses of temporary elevation answers, including reads from memory. | to see which parts of the app ask the free elevation service most, so we can cut those requests. At most 64 such counts a report; no tile numbers or positions. |

Each report also carries a random id of the app's current run and the report's number in that run, so a report that
is sent again (because its answer got lost) is counted only once.

## 7. Requests for aerial photo packs (main switch)

Where the project's server has no prebuilt 1 m aerial photo pack for an area you drive in (US and open-data countries),
the app may ask it to build one, so the next visit (yours or anyone's) loads faster. The request names only the
~15 km map square, nothing else; it is sent at most once per square every 6 hours, only with the main switch on, and
the server keeps the square to build it, not who asked (your address is used only in memory, for rate limits).
With the main switch off, nothing is asked and the photos come from their usual sources.

## 8. Requests for prebuilt road decisions (main switch)

Where the project's server has no prebuilt road plans for an area of your version (when that feature is turned on),
the app may ask it to build them, the same way as the aerial packs above: the request names only the ~8 km map square
and the version, at most once per square every 6 hours, only with the main switch on, and the server keeps the square
to build it, not who asked. Prebuilt plans are only ever made by the project's own machine and signed; nothing your
computer makes is uploaded.

## Not telemetry: live air traffic

The live air traffic (off by default) is not part of telemetry and is not sent to us. When you turn it on, the
settings page first says what it sends and to whom: your approximate area (a point on a grid about 17 miles / 28 km
wide, never your exact position) about every 15 seconds to adsb.lol (airplanes.live or adsb.fi when adsb.lol is busy),
and, only with Flight routes on, the flight numbers around you to adsbdb.com. Nothing is sent while it is off or while
you are not in the world. These services see your internet address, as any website does. The Network load counts above
include requests to these services like any other.

## What happens to the data

- **Sole purpose**: counting players, protecting the free map services BeamNG.Earth relies on, and finding what to
  fix or speed up. The data is never sold, shared for advertising, or used to profile anyone.
- The collector adds each report to **totals**: daily histograms per version, GPU model, CPU model, settings preset,
  area type and speed band. **Individual reports are not kept.** The install id is used only to count who is online
  and is never stored next to the performance numbers.
- A breakdown (for example one GPU model) is shown only when at least **5 installs** are behind it; rarer hardware
  is grouped as "other".
- **Public pages** (earth.tgforever.net): players online, versions, systems and countries (`/players`), and a
  **performance summary** (`/performance`): fps, smoothness and world-generation speed by version, GPU, settings preset
  and area type, from these totals only.
- **Kept**: player counts as 1-minute samples for 7 days, 5-minute samples for 90 days, hourly peaks indefinitely; the
  performance totals per day. None of these can be traced back to one install.
- **Where**: the collector is a server run by the BeamNG.Earth project in the United States.
- **Your install id**: the file `telemetry_id` in the BeamNG.Earth cache folder. Delete it and you get a new id; with
  the main switch off, no id is sent at all.

## Reports you send

Separate from the statistics above: the in-game reporter's **Send to the developers** (after Ctrl+Shift+E or a
performance profile) sends one report, and only when you click **Send** in its window. It is an action you take each
time, so it works whatever the usage-statistics switches say (also with them off), but never in offline mode.

- **What**: the window lists every part and lets you read the files before sending: your title and description; the
  screenshot (optional); the location, exact or rounded to about 1 km (optional; rounded also drops the map ids,
  street names and nearby roads and buildings); the camera and the object under the screen's centre; game, PC and
  graphics details, BeamNG.Earth's settings and the names of enabled mods; the last 60 s of frame times; weather and
  time of day; the world server's version, settings, memory and loading state; the logs (optional: the world server's
  last 300 lines, the game's warnings and errors of the last 10 minutes).
- **Removed first**: user names, home folders (`C:\Users\<name>`, `/home/<name>`), the computer's name, e-mail and IP
  addresses, also in the copy kept on your computer.
- **Private**: sent to the BeamNG.Earth developers only (the project's server, earth.tgforever.net, `POST /report`).
  Reports are **not published** and are never listed publicly; only the developers can read them, with private keys,
  and they do so **with the help of AI tools, including cloud-hosted ones** (such as Claude): these can read whole
  reports, with the screenshot and the logs, to find and fix faults. Such a tool's provider handles what it reads
  under its own terms. The project's rules forbid the tools to repeat anything from a report in public
  ([docs/AI_AGENT_GUIDE.md](docs/AI_AGENT_GUIDE.md#player-reports)).
- **Stored**: each report as sent, with the time it arrived, the app version, the random install id (to group
  reports from one computer) and the country it was sent from (looked up from the connection's address, like the
  statistics above; the address itself is used only for rate limits in memory and is not stored).
  **Kept 90 days**, then deleted.
- **Limits**: at most 2 MB per report, 30 reports an hour and 100 a day per install.
- The report id the window shows (like `K7QD-3M9X`) lets you point us to your report on Discord or GitHub.

The code: `mod/beamng_earth/lua/ge/extensions/beamngEarth/reportsend.lua` (the window), `server/reportsend.py` and
`native/earthfast/src/reportpack.rs` (the scrub and the send), `native/serverlist/src/reports.rs` (the collector).

## Who runs it

BeamNG.Earth is an open-source project by TecnaGamer (github.com/TecnaGamer/BeamNG.Earth). The code that builds and
sends reports is in `server/telemetry.py` and the collector in `native/serverlist/`: anyone can check that it does
what this page says.

## A note for parents

BeamNG.Earth does not ask for anyone's age, name or contact details, and nothing in a report identifies a person. If
you would rather your child sends nothing, untick **Usage statistics** on the welcome screen or in settings.

## We ask again

If we ever want to collect a new kind of data, it is added here first and the welcome screen asks everyone again
before any of it is sent.

## Status

- **From the release with the welcome-screen choice**: sections 1 and 6 (basic statistics and network load), only after
  your choice. Releases before it sent sections 1 and 6 by default, with an off switch in settings.
- **Development builds** (the `dev.N` pre-releases): sections 2-5 (performance data) are sent from 2026-11-08 on,
  only while Performance data is ticked. The welcome screen asks everyone again first (also those who chose before).
- **Releases**: from the release after 1.8.2, sections 2-5 are sent as on the development builds, only while
  Performance data is ticked. (Earlier releases measured them and kept them next to the last report without sending.)
- **From the release after 1.9.1** (and the development builds before it): the window's own lows, what was going
  on in slow frames, time since a teleport, idle time, the game's, the system's and the graphics memory and the server's
  worker count (consent version 3: the welcome screen asks everyone again first).
- **Being added**: a **What is sent** button that shows the last report exactly as it left your computer, and the
  public performance page.

Questions or concerns: open an issue on GitHub or ask on Discord.
