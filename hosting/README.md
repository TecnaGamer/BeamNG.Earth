# hosting/

Files to run BeamNG.Earth's backend services on a machine of your own. The full picture (the tile bucket, the CDN,
the data builds, what each service does and why) is in [docs/HOSTING.md](../docs/HOSTING.md); this page is the
practical part.

| file | what it is |
|---|---|
| `deploy_serverlist.sh` | builds nothing; copies a built collector binary to the machine, installs or updates its systemd user unit and settings, restarts it and checks its endpoints |
| `systemd/bnge-serverlist.service` | the collector's unit (server list, telemetry, player reports, aerial requests) |
| `systemd/bnge-aerial-builder.service` | the on-demand aerial builder's unit (holds the bucket credentials) |
| `systemd/bnge-aerial-builder.path` | starts the builder once its credentials file exists |
| `aerial-builder/run.py` | the builder's service wrapper: credentials, disk guard, crash recovery |
| `systemd/bnge-decisions-builder.service` | the decision-archive builder's oneshot unit (no timer; started by hand) |
| `decisions-builder/run.py`, `decisions-builder/places.txt` | its wrapper (runs, resume, disk guard, conditional publish; no remote removal) and place list |
| `r2.env.example` | the credentials file's variable names, with placeholders only |

Everything runs as **systemd user units** of one ordinary user: no root service, no container. `%h` in the units is
that user's home folder.

## The machine

Any small always-on Linux box with a public address (or a tunnel) works; the project runs both services on one. The
collector needs very little; the builder uses up to 4 cores and 8 GB of RAM while it builds, and wants about 20 GB of
free disk.

Once, as root: `loginctl enable-linger <user>`, so the user's units start at boot without a login.

## The collector (native/serverlist)

1. **Build** it (on any machine):

   ```sh
   cd native/serverlist
   cargo build --release --target x86_64-unknown-linux-musl    # static: runs on any x86-64 Linux
   ```

   The musl target needs a C compiler for it (the project uses zig as CC). Or build on the machine itself with a plain
   `cargo build --release` and pass that binary as `BIN=...`.

2. **Deploy**:

   ```sh
   BOX=user@your-machine PUBLIC_URL=https://collector.example.org hosting/deploy_serverlist.sh
   ```

   Options: `AERIAL=off` (no aerial front door), `REPORTS_MAX_GB=2` (the reports' disk cap), `BIN=path`. The script
   keeps the previous binary as `bnge-serverlist.prev`; to roll back, move it back and
   `systemctl --user restart bnge-serverlist`. A restart empties the server list for about a minute, until the
   BeamMP servers announce themselves again.

3. **Put a reverse proxy with TLS in front.** The unit listens on `127.0.0.1:47640` only. With Caddy, for example:

   ```
   collector.example.org {
       reverse_proxy 127.0.0.1:47640
   }
   ```

   The collector takes a client's address from `X-Forwarded-For` only when the request comes from a local proxy, so
   nobody can list a server under someone else's address.

4. **Point clients at it** (they use the project's collector by default): `BNE_TELEMETRY_URL`,
   `BNGE_REPORT_URL`, `BNGE_AERIAL_REQUEST_URL` (docs/HOSTING.md, "Client settings"). The BeamMP server list address
   is fixed in `server/earthd.py` (`SERVER_LIST_URL`).

The collector downloads DB-IP's free IP-to-country table next to its binary and refreshes it weekly. Its settings:

| variable | default | meaning |
|---|---|---|
| `BNGE_LIST_ADDR` | `0.0.0.0:47640` (the unit sets `127.0.0.1:47640`) | where it listens |
| `BNGE_LIST_GEOIP` | `dbip-country-lite.csv.gz` next to the binary | the country table |
| `BNGE_TELEMETRY_DIR` | next to the binary | telemetry totals |
| `BNGE_TELEMETRY_TOKEN` | none (admin views off) | a private token for the admin views, made by the deploy script in `telemetry.env` (mode 600); never commit or share it |
| `BNGE_REPORTS_READ_TOKEN` | none (off) | a second, read-only key for the player reports alone ("A read-only key for the reports" below); 32 characters or more, not the token above |
| `BNGE_REPORTS_READ_FROM_VERSION` | none (that key sees every stored report) | the oldest app version whose reports that key sees, like `1.12.0-beta` or `1.12.0-beta.dev.801`; a value that is no version turns the key off |
| `BNGE_REPORTS_DIR` | `reports` next to the binary | player reports (private, kept 90 days) |
| `BNGE_REPORTS_MAX_GB` | 5 | disk cap for player reports, in GB (the deploy script sets 2) |
| `BNGE_AERIAL_SPOOL` | unset: aerial requests are refused | the spool folder the builder reads |

### A read-only key for the reports

For AI agents that triage player reports. It opens `GET /reports/list` and `GET /reports/<id>/<file>` (whole reports,
screenshots and logs included) and nothing else, at most 300 reads an hour and 1500 in 24 hours (counted in memory: a
restart starts over). Every read, with either key, writes a line to the unit's log
(`journalctl --user -u bnge-serverlist | grep 'reports: read'`): time, key, report id, file name.

Make it on the machine itself, in bash (start `bash` first if your shell is fish); the deploy script's unit reads the
file when it exists. This prints no key:

```bash
cd ~/bnge-serverlist
(umask 077; printf 'BNGE_REPORTS_READ_TOKEN=%s\n' "$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')" > reader.env)
systemctl --user restart bnge-serverlist
journalctl --user -u bnge-serverlist -n 20 | grep 'read key'    # "reports: the read key is on, for ..."
```

**Which reports it sees.** Without a cut-off: every stored report, also those of players whose send window did not yet
say that the developers use AI tools to read reports. With one: only reports both made and sent with that app version or
a newer one. Take the first version whose send window has the sentence (`report.upload.privacy` in its
`locales/en.json`), a release or a development build:

```bash
echo 'BNGE_REPORTS_READ_FROM_VERSION=<that version>' >> ~/bnge-serverlist/reader.env    # once; edit the line to change it
systemctl --user restart bnge-serverlist
```

Every other report, also one whose version is not known, does not exist for this key: not in the list, its totals or the
errors. The main token sees all as before. The cut-off goes by version and not by date, as an older app shows the old
text for as long as it is used. (An app updated while the game runs on can still show the old window until the game is
restarted.)

**In a Claude cloud environment**, store the value as a network secret for the collector's host (header `Authorization`,
prefix `Bearer`): the sessions never hold it, and run `python3 tools/pull_reports.py list --proxy-auth`. The proxy adds
the key to every request to that host, from any program in any session of that environment, so:

- make an environment of its own, personal and used for nothing but report triage (not the default one);
- set its network access to **Limited**, with only the hosts the triage needs;
- never check out, build or run outside contributors' code (PRs, forks) in it, and start no other work there;
- name the rules in each task's prompt, as no file loads them by itself: "Follow docs/AI_AGENT_GUIDE.md, Player reports";
- read what such a session wants to push before it becomes public.

**Revoke** it: `rm ~/bnge-serverlist/reader.env`, restart the unit, and delete the network secret. **Replace** it: the
commands above again (the first writes the file anew: add the cut-off line again), then delete the old network secret
and only then add the new one. A saved secret cannot be viewed again, and of two for one host only one is sent.

## The on-demand aerial builder

It takes the cells the collector spooled, builds their 1 m packs with `tools/build_aerial_packs.py` and uploads them
and the region's coverage file to the bucket. It is the only process that holds bucket credentials; the collector
never does.

On the machine, as the service user:

```sh
# 1. the code, copied from ONE BeamNG.Earth commit (a release tag is best)
mkdir -p ~/bnge-builder/aerial/tools ~/bnge-builder/aerial/server && chmod 700 ~/bnge-builder
#    from a checkout of that commit:
#    tools/aerial_ondemand.py tools/build_aerial_packs.py   -> ~/bnge-builder/aerial/tools/
#    server/tilepack.py server/dnp.py server/fast.py         -> ~/bnge-builder/aerial/server/
#    hosting/aerial-builder/run.py                           -> ~/bnge-builder/aerial/
#    and write the commit's SHA to ~/bnge-builder/aerial/COMMIT

# 2. its Python (3.12 works): numpy, Pillow >= 11.3 (AVIF), rasterio (GDAL), the aws CLI
python3 -m venv ~/bnge-builder/aerial/venv
~/bnge-builder/aerial/venv/bin/pip install numpy "Pillow>=11.3" rasterio awscli
~/bnge-builder/aerial/venv/bin/pip freeze > ~/bnge-builder/aerial/requirements.lock

# 3. the units
cp hosting/systemd/bnge-aerial-builder.service hosting/systemd/bnge-aerial-builder.path ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now bnge-aerial-builder.path

# 4. the credentials (see r2.env.example); the path unit starts the builder within seconds
umask 077; cp r2.env.example ~/bnge-builder/r2.env; nano ~/bnge-builder/r2.env; chmod 600 ~/bnge-builder/r2.env
journalctl --user -u bnge-aerial-builder -n 20      # "aerial builder up"; "R2 credentials missing": a name is wrong
```

Check what it would do, without network or uploads:

```sh
~/bnge-builder/aerial/venv/bin/python ~/bnge-builder/aerial/run.py ~/bnge-builder/aerial-spool ~/bnge-builder/aerial-work --dry-run
```

The spool has five folders: `queue/`, `building/`, `done/`, `none/` (no open photos there) and `failed/`. An entry
is an empty file named `<x>_<y>` (a zoom-11 tile, about 15 km across); nothing about who asked is stored.

Settings in the unit: 6 worker processes, `Nice=15`, idle IO priority, `CPUQuota=400%`, `MemoryMax=8G`, and a disk
guard (`--min-free-gb 20`: no new cell starts with less free). A cell's work folder is about 60 MB and is removed
after the upload. A full cell is 64 + 21 packs, roughly 5 to 8 minutes at these limits.

**Pause:** `systemctl --user stop bnge-aerial-builder.path bnge-aerial-builder.service` (stop the path unit too, or it
starts the service again). **Off at boot:** `systemctl --user disable bnge-aerial-builder.path`.
**Update:** copy the five files from a new commit, update `COMMIT`, `systemctl --user restart bnge-aerial-builder`.

## The decision-archive builder

It builds the signed decision archives (docs/HOSTING.md, "Signed decision archives") of the places in `places.txt`
and uploads them. It holds the signing key, which never leaves the box.

```sh
# on the box, from a checkout of the release commit C:
mkdir -p ~/bnge-builder/decisions && cd ~/bnge-builder/decisions
mkdir -p src && git -C <repo> archive C server tools/build_decisions.py docs/PLACES.md | tar -x -C src
echo C > COMMIT
cp <repo>/hosting/decisions-builder/run.py <repo>/hosting/decisions-builder/places.txt .
python3 -m venv venv && venv/bin/pip install -r src/server/requirements.txt awscli
cp <repo>/hosting/systemd/bnge-decisions-builder.service ~/.config/systemd/user/ && systemctl --user daemon-reload
```

**Run** after each release and after each weekly data build: `run.py build --config release.json`, then
`run.py publish --gen gen/<vkey>/<gen_id>` through the unit's environment. `run.py all --config release.json` does
both. The unit's `ExecStart` runs `all --config %h/bnge-builder/decisions/release.json` (write that config first;
the old `--places-file` line exits 2). Follow it with `journalctl --user -u bnge-decisions-builder -f`. On success it prints
`published <vkey>: generation <id>` and then the public check (only `correct 200` allows the `cdn.json` flip). The
unit has no `[Install]` section and there is no timer. Settings: `Nice=15`, idle IO priority, `CPUQuota=400%`,
`MemoryMax=12G`. No job attempt, assemble or block sync starts with less than 20 GB free or with the cache over
15 GB (exit 5: free space, then `build --run RUN`). Exit codes and the next step are in `run.py`'s docstring.
`runs/` and `gen/` are never removed by code (`run.py status` shows their sizes), and nothing is ever removed from
the bucket. **Off:** leave `decisions` out of the switch file; the builder only runs when started.

## Keep secrets off the repo

Never commit `r2.env`, `telemetry.env`, `reader.env` or a decision signing key, and never put their values on a command line, in a
log or in an issue. The scripts here read them only from files with mode 600 and never print them.
