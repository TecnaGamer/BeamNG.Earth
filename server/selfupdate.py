"""One-click update (GitHub #140, 2026-10-22: "an automatic updater or button that makes it easier to update the mod").

The in-game update notice (core.lua) has an "Update now" button for the packaged app (the Windows .exe, the Linux
AppImage). The server then downloads that platform's file of GitHub's latest release (a development build: the newest
release or pre-release, updates.newest_release) and checks it against the SHA-256 digest GitHub publishes for the
release asset. Linux: the AppImage is replaced in place (a temp file in the same folder, os.replace onto the running
file: the running process keeps the old inode), so the player keeps their own file name and gets no second file.
Windows cannot replace a running .exe: the new file is put beside it under its own release name (BeamNG.Earth-
<version>.exe) and noted in STAGED, and the next time the old copy starts the launcher hands over to it (staged()).
The notes (STAGED, BLOCKED) live in the app's data folder (apppaths.data_dir), not beside the file (2026-11-28: a
player's Desktop filled with json files); a note found beside the file is moved there once.

Only this project's own releases are fetched (api.github.com/repos/<REPO>, assets under github.com/<REPO>/releases),
and a file whose digest is missing or wrong is deleted, never run. A source copy (git) is told to pull instead.
"""
import hashlib
import json
import os
import ioprofiler
import re
import sys
import tempfile
import urllib.request

import netfetch
import updates

API_URL = updates.LATEST_API
ASSET_PREFIX = f"https://github.com/{updates.REPO}/releases/download/"
STAGED = "BeamNG.Earth-update.json"     # in meta_dir(): {"version", "path" (a file name beside the running copy), "sha256"}
# there too: a downloaded version Windows would not start (Smart App Control: an unsigned .exe, no "run anyway";
# GitHub #823): {"version", "by"}, not offered again (earthd.check_update)
BLOCKED = "BeamNG.Earth-update-blocked.json"
CHUNK = 1 << 16
APP_PATH_ENV = "BNE_APP_PATH"   # the launcher's note of the packaged file's real path for its children (the server)
META_DIR = None                 # tests: a folder for the notes instead of apppaths.data_dir()


class UpdateError(RuntimeError):
    """The update could not be downloaded or checked (the message says why, for the player)."""


def packaged_path(environ=None, frozen=None, executable=None):
    """The running packaged app's file (the .exe, the .AppImage), or None for a source copy. An AppImage's file is
    named by BNE_APP_PATH (the launcher's note, inherited by the server), else APPIMAGE (set by the AppImage runtime),
    else ARGV0 (resolved against OWD) when that is a real file outside the AppImage's mount; a frozen app without
    them is its own executable (an extracted AppImage, the Host zip's binary)."""
    environ = os.environ if environ is None else environ
    for key in (APP_PATH_ENV, "APPIMAGE"):
        if environ.get(key):
            return environ[key]
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        exe = executable or sys.executable
        appdir = environ.get("APPDIR")
        if appdir and os.path.abspath(exe).startswith(os.path.abspath(appdir) + os.sep) and environ.get("ARGV0"):
            a = environ["ARGV0"]
            a = a if os.path.isabs(a) else os.path.join(environ.get("OWD") or os.getcwd(), a)
            if os.path.isfile(a) and not os.path.abspath(a).startswith(os.path.abspath(appdir) + os.sep):
                return os.path.abspath(a)
        return exe
    return None


def note_app_path(environ=None):
    """Launcher: put the AppImage's real path in the environment under APP_PATH_ENV, for every child (the world server
    runs selfupdate; the AppImage runtime's own variables are stripped from some children)."""
    environ = os.environ if environ is None else environ
    if environ.get(APP_PATH_ENV):
        return environ[APP_PATH_ENV]
    p = packaged_path(environ)
    if p and (environ.get("APPIMAGE") or asset_suffix(p, environ)):
        environ[APP_PATH_ENV] = p
        return p
    return None


def asset_suffix(path, environ=None):
    """The release asset kind that replaces the packaged file at path, or None. The AppImage runtime's own file is an
    AppImage whatever it is called (no extension, or renamed by Gear Lever / AppImageLauncher)."""
    p = str(path or "")
    environ = os.environ if environ is None else environ
    if p.lower().endswith(".exe"):
        return ".exe"
    if p.lower().endswith(".appimage"):
        # (any case: AppImage managers rename the file, e.g. "...-x86_64.appimage" (a player, 2026-11-24: "not a packaged
        # BeamNG.Earth file"); the release asset is always ".AppImage")
        return ".AppImage"
    for key in (APP_PATH_ENV, "APPIMAGE"):
        if p and environ.get(key) and os.path.abspath(environ[key]) == os.path.abspath(p):
            return ".AppImage"
    return None


def not_packaged_message(path, environ=None):
    """Why path is not an updatable packaged file, in the player's words (it names the path it saw)."""
    environ = os.environ if environ is None else environ
    p = str(path)
    seen = f" (seen: {p})"
    if "/.mount_" in p or environ.get("APPDIR") and p.startswith(environ["APPDIR"]):
        return ("BeamNG.Earth could not find its own AppImage file" + seen + ". Start it from the .AppImage file "
                "itself, or download the new version from the releases page.")
    if "squashfs-root" in p or os.path.basename(p) == "AppRun":
        return ("this is an extracted AppImage" + seen + ", which cannot update itself. Download the new AppImage "
                "from the releases page.")
    if os.name != "nt" and "host" in os.path.basename(p).lower():
        return "the Host build cannot update itself" + seen + ". Download the new Host zip from the releases page."
    return f"not a packaged BeamNG.Earth file: {os.path.basename(p)}" + seen + ". Download the new version from the releases page."


def meta_dir():
    """The folder for the update notes (STAGED, BLOCKED): the app's data folder."""
    if META_DIR:
        return META_DIR
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import apppaths
        return apppaths.data_dir()
    except Exception:
        if os.name == "nt":
            base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
            return os.path.join(base, "beamng-earth")
        return os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth")


def _note_path(name, folder):
    """The note's file in meta_dir(). A note of the old kind beside the running file (folder) is moved there once (when
    the new place has none) and removed."""
    md = meta_dir()
    new = os.path.join(md, name)
    old = os.path.join(folder, name)
    if os.path.abspath(old) != os.path.abspath(new):
        try:
            if os.path.isfile(old):
                if not os.path.exists(new):
                    os.makedirs(md, exist_ok=True)
                    with open(old, "rb") as f:
                        data = f.read(1 << 16)
                    json.loads(data.decode("utf-8"))
                    with open(new + ".tmp", "wb") as f:
                        f.write(data)
                    os.replace(new + ".tmp", new)
                _remove(old)
            _remove(old + ".tmp")
        except (OSError, ValueError):
            _remove(old)
    return new


def _write_note(name, folder, data):
    md = meta_dir()
    os.makedirs(md, exist_ok=True)
    _note_path(name, folder)
    tmp = os.path.join(md, name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, os.path.join(md, name))


def pick(release, suffix):
    """(version, name, url, size, sha256) of the release's asset for suffix, or None. Only this project's assets with
    a SHA-256 digest count."""
    if not isinstance(release, dict) or not suffix:
        return None
    version = str(release.get("tag_name") or "").lstrip("v")
    if updates.parse(version) is None:
        return None
    for a in release.get("assets") or ():
        name, url, digest = str(a.get("name") or ""), str(a.get("browser_download_url") or ""), str(a.get("digest") or "")
        if not name.endswith(suffix) or not url.startswith(ASSET_PREFIX) or "/" in name or "\\" in name:
            continue
        if not digest.startswith("sha256:") or len(digest) != 71:
            continue
        return version, name, url, int(a.get("size") or 0), digest[7:].lower()
    return None


def _get_json(net, url):
    with net.session(url, kind="demand") as s:
        req = urllib.request.Request(url, headers={**s.headers, "Accept": "application/vnd.github+json"})
        with ioprofiler.urlopen(req, timeout=30, context=netfetch.windows_ssl_context()) as resp:
            s.status = resp.status
            body = resp.read(4 << 20)
            s.nbytes = len(body)
    return json.loads(body.decode("utf-8", "replace"))


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(net, current, path=None, progress=None):
    """Download the latest release's file for the packaged app at path (default: this one) beside it and stage it.
    Returns (version, the new file's path). progress(done bytes, total bytes) is called as it goes. Raises
    UpdateError (no newer release, a source copy, no matching asset, a bad download)."""
    path = path or packaged_path()
    if not path:
        raise UpdateError("this copy runs from source: update it with git pull")
    suffix = asset_suffix(path)
    if not suffix:
        raise UpdateError(not_packaged_message(path))
    if updates.is_dev(current):         # a development build: the newest release or pre-release (updates.py)
        got = updates.newest_release(net, fresh=True)
        if got is None:
            raise UpdateError("GitHub did not answer")
        release = got[2]
    else:
        try:
            release = _get_json(net, API_URL)
        except (netfetch.FetchError, OSError, ValueError) as e:
            raise UpdateError(f"GitHub did not answer ({e})") from e
    got = pick(release, suffix)
    if got is None:
        raise UpdateError("the latest release has no download for this system")
    version, name, url, size, digest = got
    if not updates.newer(version, current):
        raise UpdateError(f"already up to date ({current})")
    folder = os.path.dirname(os.path.abspath(path))
    if suffix == ".AppImage" and os.name != "nt":
        return version, _replace_in_place(net, url, size, digest, path, folder, progress, version)
    dest = os.path.join(folder, name)
    if os.path.abspath(dest) == os.path.abspath(path):
        raise UpdateError("the new file has this file's name")
    if not (os.path.exists(dest) and sha256_of(dest) == digest):
        part = dest + ".part"
        _fetch_checked(net, url, size, digest, part, progress)
        os.replace(part, dest)
        note_downloaded(dest)
    if suffix == ".AppImage":
        os.chmod(dest, 0o755)
    _write_note(STAGED, folder, {"version": version, "path": name, "sha256": digest})
    return version, dest


def _fetch_checked(net, url, size, digest, part, progress, mode=0o600):
    """Download url into the file part (created now, owner-only, never executable), checked against size and digest;
    a bad or failed download is deleted (UpdateError)."""
    try:
        with net.session(url, kind="demand") as s:
            req = urllib.request.Request(url, headers=s.headers)
            with ioprofiler.urlopen(req, timeout=60, context=netfetch.windows_ssl_context()) as resp:
                final = resp.geturl()
                if not final.startswith("https://"):
                    raise UpdateError("the download was redirected off https")
                if not _release_host(final):
                    raise UpdateError("the download was redirected to a host that is not GitHub's")
                s.status = resp.status
                done = 0
                fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode) if part else None
                with os.fdopen(fd, "wb") as f:
                    while True:
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        s.nbytes = done
                        if progress:
                            progress(done, size)
    except UpdateError:
        _remove(part)
        raise
    except (netfetch.FetchError, OSError) as e:
        _remove(part)
        raise UpdateError(f"the download failed ({e})") from e
    if (size and os.path.getsize(part) != size) or sha256_of(part) != digest:
        _remove(part)
        raise UpdateError("the downloaded file did not match GitHub's checksum (deleted)")


# where a GitHub release asset's redirect may land (its own hosts only; the test server's FakeResp uses the same)
RELEASE_HOSTS = ("github.com", "githubusercontent.com")


def _release_host(url):
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in RELEASE_HOSTS)


def _replace_in_place(net, url, size, digest, path, folder, progress, version):
    """Linux: the AppImage at path replaced by the checked download (a temp file in the same folder with a name of our
    own, owner-only until checked, then 0755, then os.replace onto path: the running process keeps the old inode)."""
    if not os.access(folder, os.W_OK):
        raise UpdateError(f"the folder {folder} is not writable, so the AppImage cannot be replaced there. "
                          "Download the new version from the releases page.")
    try:
        fd, tmp = tempfile.mkstemp(prefix=".bne-update-", suffix=".part", dir=folder)
        os.close(fd)
    except OSError as e:
        raise UpdateError(f"the update could not be saved in {folder} ({e})") from e
    try:
        _fetch_checked(net, url, size, digest, tmp, progress)
        os.chmod(tmp, 0o755)
        os.replace(tmp, path)
    except OSError as e:
        _remove(tmp)
        raise UpdateError(f"the update could not replace {os.path.basename(path)} ({e})") from e
    except BaseException:
        _remove(tmp)
        raise
    return path


def staged(current, path=None):
    """The downloaded newer copy to start instead of this one (its path), or None. Checked again by its digest; the
    note is removed when that file is gone or changed (kept when it is not newer: the new copy itself reads it, and the
    old one, started again from the player's shortcut, still hands over)."""
    path = path or packaged_path()
    if not path:
        return None
    folder = os.path.dirname(os.path.abspath(path))
    note = _note_path(STAGED, folder)
    try:
        with open(note, encoding="utf-8") as f:
            d = json.load(f)
        version, name, digest = str(d["version"]), str(d["path"]), str(d["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    new = os.path.join(folder, os.path.basename(name))
    if not updates.newer(version, current) or os.path.abspath(new) == os.path.abspath(path):
        return None
    if not (os.path.isfile(new) and sha256_of(new) == digest):
        _remove(note)
        return None
    return new


def drop_staged(path=None, blocked_by=None):
    """Forget the downloaded copy (its note): it would not start (launcher.hand_over), so this one runs from now on.
    blocked_by (e.g. "smart_app_control"): its version is remembered (BLOCKED) and not offered again (blocked)."""
    path = path or packaged_path()
    if not path:
        return
    folder = os.path.dirname(os.path.abspath(path))
    note = _note_path(STAGED, folder)
    if blocked_by:
        try:
            with open(note, encoding="utf-8") as f:
                version = str(json.load(f)["version"])
            _write_note(BLOCKED, folder, {"version": version, "by": str(blocked_by)})
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _remove(note)


def blocked(path=None):
    """{"version", "by"} of the newest downloaded version Windows would not start (drop_staged), or None."""
    path = path or packaged_path()
    if not path:
        return None
    try:
        with open(_note_path(BLOCKED, os.path.dirname(os.path.abspath(path))), encoding="utf-8") as f:
            d = json.load(f)
        return {"version": str(d["version"]), "by": str(d.get("by") or "")}
    except (OSError, ValueError, KeyError, TypeError):
        return None


# Old copies (GitHub #900: "~300 MB of old copies after a few days of dev builds"): every update leaves the previous
# file beside the new one, and a shortcut to an old file still works (it hands over, staged()), so they cannot all go.
# Kept: this copy, the newest older one (to go back to: the SAC case of #823), every copy a hand-over started from
# (the player's shortcut points at it: HANDED_OVER_FROM, noted in KEEP), and, while no such copy is known, the oldest
# (the one first downloaded, most likely the shortcut's). The rest of BeamNG.Earth-<version> files of this kind that
# are older than this copy are deleted (one still running stays: Windows refuses, _remove ignores it), but only files
# this updater downloaded itself (DOWNLOADED, noted by download()): a copy the player downloaded by hand, which a
# shortcut may point at before any hand-over has noted it, and every copy from before this list existed, stay.
KEEP = "BeamNG.Earth-keep.json"         # beside the copies: {"started_from": [file names]}
DOWNLOADED = "BeamNG.Earth-downloaded.json"     # beside them too: {"downloaded": [file names download() fetched]}
HANDED_OVER_FROM = "BNE_HANDED_OVER_FROM"   # (the environment of a copy a hand-over started: the old copy's path)
COPY_NAME = re.compile(r"^BeamNG\.Earth-(?P<v>.+?)(?:-x86_64)?(?P<s>\.exe|\.AppImage)$", re.IGNORECASE)


def _kept(folder):
    try:
        with open(os.path.join(folder, KEEP), encoding="utf-8") as f:
            got = json.load(f).get("started_from") or []
        return [os.path.basename(str(n)) for n in got if n]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def _downloaded(folder):
    try:
        with open(os.path.join(folder, DOWNLOADED), encoding="utf-8") as f:
            got = json.load(f).get("downloaded") or []
        return [os.path.basename(str(n)) for n in got if n]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def note_downloaded(dest):
    """Note the file dest (a path) as one download() fetched: prune_old may delete it once it is old. Names whose file
    is gone are dropped from the note."""
    folder = os.path.dirname(os.path.abspath(dest))
    name = os.path.basename(dest)
    names = [n for n in _downloaded(folder) if n != name and os.path.isfile(os.path.join(folder, n))]
    tmp = os.path.join(folder, DOWNLOADED + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"downloaded": names + [name]}, f)
        os.replace(tmp, os.path.join(folder, DOWNLOADED))
    except OSError:
        _remove(tmp)


def note_started_from(old, path=None):
    """Keep the copy old (a path) from now on: a hand-over started this one from it (the player's shortcut)."""
    path = path or packaged_path()
    if not (path and old):
        return
    folder = os.path.dirname(os.path.abspath(path))
    if os.path.dirname(os.path.abspath(old)) != folder:
        return
    names = _kept(folder)
    name = os.path.basename(old)
    if name in names:
        return
    tmp = os.path.join(folder, KEEP + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"started_from": names + [name]}, f)
        os.replace(tmp, os.path.join(folder, KEEP))
    except OSError:
        _remove(tmp)


def prune_old(current, path=None, remove=None):
    """Delete the old copies beside this one that this updater downloaded and nothing needs (KEEP's comment). Returns
    the deleted files' names."""
    path = path or packaged_path()
    suffix = asset_suffix(path)
    if not (path and suffix and updates.parse(current)):
        return []
    folder = os.path.dirname(os.path.abspath(path))
    me = os.path.basename(path).lower()
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    fetched = {n.lower() for n in _downloaded(folder)}
    old = []
    for n in names:
        m = COPY_NAME.match(n)
        if (not m or n.lower() not in fetched or n.lower() == me or m.group("s").lower() != suffix.lower()
                or not os.path.isfile(os.path.join(folder, n)) or not updates.newer(current, m.group("v"))):
            continue
        old.append((updates.parse(m.group("v")), n))
    if len(old) < 2:
        return []
    old.sort()
    kept = {n.lower() for n in _kept(folder)}
    keep = {old[-1][1].lower()} | kept
    if not kept:
        keep.add(old[0][1].lower())
    out = []
    for _v, n in old:
        if n.lower() in keep:
            continue
        p = os.path.join(folder, n)
        (remove or _remove)(p)
        if not os.path.exists(p):
            out.append(n)
    return out


def _remove(p):
    try:
        os.remove(p)
    except OSError:
        pass
