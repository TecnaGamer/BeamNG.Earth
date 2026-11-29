# Quick start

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
