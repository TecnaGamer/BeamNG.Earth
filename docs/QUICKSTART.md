# Quick start

Install, launch and drive. The troubleshooting section is at the end.

From the download to driving in a few minutes.

## What you need

- **BeamNG.drive**, started once (tested with 0.40.x).
- An **internet connection**: the world is downloaded while you play.
- **Disk space** for the cache: 20 GB by default, any size in **Settings → Storage**.

Playing the release download needs nothing else. Playing from the source needs **Python 3.10+**
(Windows: tick *Add python.exe to PATH*; 64-bit 3.12 is the smoothest).

## Install and play

**Release download**

1. Unzip `BeamNG.Earth-<version>.zip` anywhere you like.
2. Windows: double-click `scripts/run_server.bat` (it runs the installer the first time).
   Linux: `python3 install.py`, then `scripts/run_server.sh`.
3. Leave that window open and start BeamNG.drive: **Freeroam → BeamNG.Earth**.

**The one-file app** (`.exe` / `.AppImage`, on the Releases page) does all of it, the game included.

Running the installer again is safe: it only changes what is out of date.

## Going places

- **M** opens the world map. Drag to pan, scroll to zoom.
- Type in the search box: landmarks and places as you type, streets and addresses on Enter, or
  "highest bridge in Switzerland", "race track near Lyon", a "latitude, longitude".
- **Left-click**: GPS route there (distance, driving time, the game's route arrows on the road).
  **Right-click**: teleport, set the destination, or save the place.
- **Autodrive** drives the route by itself, in lane and at the limit. Press it again to take over.
- A new area is built while you watch; coming back is much faster.

## The screen

A slim bar shows the street, town and country, and how much of the world is loaded after a
teleport. Turn it off in the settings page, with the place names.

Traffic, parked cars and police follow the game's own settings, in the level's start options or the
radial menu.

## Something wrong?

- **Press Ctrl+Shift+E** where it happens. The mod notes the place, your hardware, the settings and
  the frame times. Pick the kind, write what you saw, Save.
- Stutters or low fps: **Ctrl+Shift+Y** records 30 s of frame times, then opens the same window.
- **Send to the developers** sends the report privately, after showing exactly what goes. Or use
  **Open GitHub issue page** for a public issue.
- The world server's log has the detail for anything slow:
  `%LOCALAPPDATA%\beamng-earth\logs\server.log` (Windows), `~/.cache/beamng-earth/logs/server.log`
  (Linux). It starts over with each app start, so send it right after it happens. It records your
  machine, the settings, every hitch and frame-rate drop with the place and what was loading, and a
  summary a minute.

## Troubleshooting

- **"Looking for the world server"**: the app is not running (or not yet). Start it, wait a few
  seconds; the game reconnects by itself.
- **The level is not in the list**: the mod went into another user folder. Run the installer with
  `--user-dir "<the folder BeamNG shows under Options → Other>"`.
- **DuckDB will not install on Windows** ("No matching distribution found"): use 64-bit Python 3.12,
  rename `.venv` to `.venv-backup` and run `py -3.12 install.py` (an existing `.venv` keeps its
  interpreter, so reinstalling Python alone changes nothing), or use the one-file `.exe`.
- **Windows Firewall asks about Python**: the server only talks to the game on your own computer
  (port 47613); private networks are enough, or cancel.
- **After an update**: unzip the new version and start it; it copies the new mod in and updates the
  packages by itself.

## Credits

The map comes from free and open data (USGS, Copernicus Sentinel-2 via ESA WorldCover and EOX,
Mapterhorn, OpenStreetMap and Overture contributors, and many more). Licences and attribution:
[docs/CREDITS.md](CREDITS.md). BeamNG.Earth is an unofficial fan project, not made or endorsed by
BeamNG GmbH.

## Launch steps

<!-- Added to the end of every release's notes (tools/release_notes.py, .github/workflows/release.yml); {version} is the release's version. Keep it in step with README "Install and play". -->
## How to launch BeamNG.Earth

BeamNG.Earth is **not** a normal mod: it needs its own app running next to the game, because the app builds the real
world while you drive. **Don't** put a zip into your `mods` folder, and **don't** start the game from Steam: start the
app instead, and it starts the game for you.

1. **Start Steam** (it only needs to be running; you don't press Play).
2. **Download** the app for your system from the Assets list below:
   - **Windows:** `BeamNG.Earth-{version}.exe`
   - **Linux / Steam Deck:** `BeamNG.Earth-{version}-x86_64.AppImage`. Make it executable first (right-click >
     Properties > "Allow executing", or `chmod +x BeamNG.Earth-{version}-x86_64.AppImage`).
3. **Run the file you downloaded** (double-click it).
   - Windows may say "Windows protected your PC": click **More info**, then **Run anyway**.
   - A console window opens. It installs the mod into the game, starts the world server, then starts BeamNG.drive.
     **Keep this window open while you play.** Closing the game stops it.
   - On Windows, BeamNG's usual launch options window appears: pick your renderer and press **Play**.
4. **In the game:** main menu > **Freeroam** > pick the **BeamNG.Earth** level.
5. **Pick a place:** press **M** for the world map. Search a town or address, **right-click** to teleport there,
   **left-click** to set a GPS route. The first visit to a place takes a little while to download.

**Multiplayer (BeamMP):** start the BeamNG.Earth app the same way (it starts BeamMP with the game; the first time it
offers to install BeamMP's launcher). In the game: main menu > **More** > **BeamMP**, log in, then pick the
**BeamNG.Earth** category in the server browser. Every player needs the app running, and the same version as the
server.

**Updating:** the game tells you when a new version is out. Click **Update now** in that notice, and the next time
you start the app it runs the new version. Or download the new file from the releases page and run it the same way.

**Need help?** Ask in the TGForever Discord: [discord.gg/tgf](https://discord.gg/tgf). More detail is in the
[README](https://github.com/TecnaGamer/BeamNG.Earth#install-and-play).

## Startup and relaunch troubleshooting

## Waiting at "Multiplayer starting BeamMP"

The world companion is running, but the optional BeamMP launcher has not finished
starting. Its own update or download can stall before the game opens.

Close the waiting Earth window, then start single-player immediately:

```powershell
& ".\BeamNG.Earth-<VERSION>.exe" --no-beammp
```

Linux: `./BeamNG.Earth-<VERSION>-x86_64.AppImage --no-beammp`. Replace `<VERSION>`
with the downloaded filename's version. This skips BeamMP for one launch without
uninstalling it or changing saved settings.

The relaunch fixes limit the normal wait for an installed BeamMP launcher to 30
seconds, then stop that owned attempt and continue to the game. Use
`--beammp-wait 120` for a slower update. Initial installation or a missing launcher's
Linux build remains a separate operation. The console shows the limit and log paths.

On Windows, BeamMP's detailed output is usually `Launcher.log` beside its executable;
redirected `beammp-launcher.log` can be empty. Earth's companion log is
`%LOCALAPPDATA%\beamng-earth\logs\server.log`.

## The starting map stays at "Loading the ground"

The loading bar shows the current preparation phase when the companion supports
it. A cold location can take longer than a cached one. The mod allows five minutes
in total, including retries. It retries reported preparation failures up to five
attempts with backoff. If the game cannot import files the companion already
prepared, it tries those same files up to three times, without rebuilding them.

After the limit, the loading bar and a game message explain the failure. Save the
companion log (and the game log for an import failure), then select the location
again on the map. A timeout does not start more generation jobs automatically;
the server may still be finishing the abandoned request. Selecting an uncached
place in offline mode requires downloading its data first.

If the companion fails before the game opens, the launcher distinguishes an exit
from a startup timeout and displays the last startup step and error when present,
plus the full log's path. A semaphore cleanup warning alone does not identify why
the process stopped. See initial-loading validation
for the automated coverage and remaining game checks.

## The world server is already running

Close the previous Earth window first. The companion normally listens on loopback
port 47613. A port conflict alone does not prove its owner is safe to kill: the
launcher does not terminate arbitrary processes or take over a live companion.

Windows uses a short game-exit grace period; Linux retains its longer grace period
for Steam/container process handoffs. Windows CEF helpers with explicit `--type=`
arguments do not count as the main game. If command-line inspection is unavailable,
process detection remains conservative.

A game that never starts no longer leaves Earth waiting indefinitely. The startup
deadline is three minutes without a game or BeamNG launcher dialog; an open dialog
can remain open. `--no-game` intentionally runs a persistent companion.

If the actual game is stuck after a crash, save diagnostics and close it through
Task Manager. Earth does not force-close a running game or reset Steam, caches,
mods, or graphics settings.

## Acceptance checks

1. Start with `--no-beammp`, reach the game menu and connect to Earth.
2. Close the game, wait for Earth to exit, and start again. Verify the port is
   released and only one companion runs.
3. Cancel the BeamNG launch dialog and verify Earth stops after its startup deadline.
4. With BeamMP unavailable, verify its displayed timeout and single-player fallback.
   Test successful multiplayer separately when BeamMP can finish starting.
5. Close Earth while its companion prepares data and verify owned workers exit.

Automated tests use mocked clocks for startup decisions and isolated real process
trees with ephemeral ports for shutdown. They do not certify multiplayer gameplay
or diagnose native game crashes.
