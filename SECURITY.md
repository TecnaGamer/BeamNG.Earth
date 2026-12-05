# Security policy

For anyone who finds a security problem in BeamNG.Earth.

## Reporting a vulnerability

Please report it privately, not in a public issue, pull request or Discord channel.

Use GitHub's private reporting: the repository's **Security** tab, then **Report a vulnerability**
([direct link](https://github.com/TecnaGamer/BeamNG.Earth/security/advisories/new)). Only the maintainers can see it.

Include what you found, the version or commit, steps to reproduce, and what an attacker could do with it.
Please give us a reasonable time to fix it before you talk about it in public. We will credit you in the advisory
and the changelog unless you ask us not to. We are a small team and cannot promise a response time.

If you think a secret (a token or signing key) has leaked, report it the same way so it can be revoked.

## In scope

- The launcher, installer and the packaged app (`launcher.py`, `install.py`, `start.py`, the AppImage and `.exe`).
- The update check and the one-click updater (`server/updates.py`, `server/selfupdate.py`), including digest checks.
- Signature and digest checks on downloaded data (for example the signed archives in `server/decisions.py` and
  `server/lidarz.py`).
- Anything that downloads, unpacks or deserialises data: `server/netfetch.py`, the CDN client, cache files, add-ons
  (`server/addons.py`).
- The local server protocol between the world server and the mod, and the BeamMP plugin (`beammp/`).
- The report and telemetry collector (`native/serverlist`) and what it stores ([TELEMETRY.md](TELEMETRY.md)).

## Out of scope

- Bugs in BeamNG.drive, BeamMP or third-party add-ons themselves (report those to their authors).
- Problems that need an attacker who already controls the player's PC or user account.
- Wrong or missing map data (please open a normal issue).
