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
import secrets
import stat
import sys
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

import netfetch
import updates

API_URL = updates.LATEST_API
ASSET_PREFIX = f"https://github.com/{updates.REPO}/releases/download/"
STAGED = "BeamNG.Earth-update.json"     # in meta_dir(): {"version", "path" (a file name beside the running copy), "sha256"}  (Windows: beside the .exe)
# there too: a downloaded version Windows would not start (Smart App Control: an unsigned .exe, no "run anyway";
# GitHub #823): {"version", "by"}, not offered again (earthd.check_update)
BLOCKED = "BeamNG.Earth-update-blocked.json"
CHUNK = 1 << 16
APP_PATH_ENV = "BNE_APP_PATH"   # the launcher's note of the packaged file's real path for its children (the server)
IS_WIN = os.name == "nt"
RESTARTED_ENV = "BNE_UPDATER_RESTARTED"   # set in a copy an update restarted: it does not update and restart again
PART_PREFIX = ".bne-update-"
# the only hosts a request or a redirect may reach (GitHub's API, its release pages, and its asset delivery)
ALLOWED_HOSTS = frozenset({"api.github.com", "github.com", "objects.githubusercontent.com",
                           "release-assets.githubusercontent.com"})
APP_ID_ENV = "BNE_APP_ID"       # "<st_dev>:<st_ino>" of the AppImage file when the launcher started (set afresh with BNE_APP_PATH)
RELEASES_URL = f"https://github.com/{updates.REPO}/releases/latest"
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
    """Launcher: set BNE_APP_PATH afresh for every child (the world server runs selfupdate; the AppImage runtime's own
    variables are stripped from some children). Never keeps an inherited value: only a path derived here, from the
    AppImage runtime's APPIMAGE (or its ARGV0), is passed on. Returns it, or None."""
    environ = os.environ if environ is None else environ
    environ.pop(APP_PATH_ENV, None)
    environ.pop(APP_ID_ENV, None)
    p = packaged_path(environ)
    if p and (environ.get("APPIMAGE") or asset_suffix(p, environ) == ".AppImage") and os.path.isabs(p):
        environ[APP_PATH_ENV] = p
        try:
            st = os.stat(p)
            environ[APP_ID_ENV] = f"{st.st_dev}:{st.st_ino}"
        except OSError:
            pass
        return p
    return None


def asset_suffix(path, environ=None):
    """The release asset kind that replaces the packaged file at path, or None. The AppImage runtime's own file is an
    AppImage whatever it is called (no extension, or renamed by Gear Lever / AppImageLauncher); verified_appimage then
    checks it really is the running one before anything is written."""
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


def _inside(path, folder):
    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(folder)]) == os.path.realpath(folder)
    except ValueError:
        return False


def verified_appimage(environ=None):
    """(realpath, lstat) of the running AppImage's file, or UpdateError. The environment only names it: APPIMAGE (the
    runtime's) and BNE_APP_PATH (the launcher's, set afresh) must agree once symlinks are resolved in every component;
    it must be an absolute path to a regular ELF file outside APPDIR (the mount), and where /proc shows what was
    mounted at APPDIR it must be this file."""
    environ = os.environ if environ is None else environ
    named = [environ[k] for k in ("APPIMAGE", APP_PATH_ENV) if environ.get(k)]
    if not named:
        raise UpdateError(not_packaged_message(packaged_path(environ) or "?", environ))
    if not all(os.path.isabs(n) for n in named):
        raise UpdateError(f"the AppImage's path is not absolute (seen: {named[0]}), so it cannot be updated safely")
    reals = {os.path.realpath(n) for n in named}
    if len(reals) != 1:
        raise UpdateError(f"BeamNG.Earth is not sure which file is the AppImage (seen: {', '.join(sorted(reals))})")
    real = reals.pop()
    try:
        st = os.lstat(real)
        with open(real, "rb") as f:
            magic = f.read(4)
    except OSError as e:
        raise UpdateError(f"the AppImage file could not be read ({e})") from e
    if not stat.S_ISREG(st.st_mode) or magic != b"\x7fELF":
        raise UpdateError(f"not a packaged BeamNG.Earth file (seen: {real}). Download the new version from the releases page.")
    appdir = environ.get("APPDIR")
    if appdir and _inside(real, appdir):
        raise UpdateError(f"BeamNG.Earth could not find its own AppImage file (seen: {real}, inside the mount). "
                          "Start it from the .AppImage file itself.")
    want = environ.get(APP_ID_ENV)
    if want and want != f"{st.st_dev}:{st.st_ino}":
        raise UpdateError("the AppImage file is not the one this BeamNG.Earth was started from (it was replaced or "
                          "moved). Close the game and start BeamNG.Earth again from your AppImage.")
    mounted = _mounted_from(appdir)
    if mounted and not _same(mounted, real):
        raise UpdateError(f"the AppImage's path ({real}) is not the file the system mounted ({mounted})")
    return real, st


def _private_group(gid):
    """Whether gid is this user's own private group (Debian, Ubuntu, Fedora: umask 002, folders 775 user:user): their
    primary group, named like them, with no other member and no other user having it as their primary group."""
    try:
        import grp
        import pwd
        me = pwd.getpwuid(os.getuid())
        g = grp.getgrgid(gid)
        if gid != me.pw_gid or g.gr_name != me.pw_name or any(m != me.pw_name for m in g.gr_mem):
            return False
        return all(u.pw_gid != gid or u.pw_uid == me.pw_uid for u in pwd.getpwall())
    except (ImportError, KeyError, OSError):
        return False


def folder_problem(folder, home=None):
    """None when folder and every ancestor up to the home folder (or the root) can only be changed by this user or root
    (not group- or other-writable, unless sticky and root's, like /tmp, or group-writable by the user's own private group); else the player's message: in a shared folder
    another user could swap the file between the check and the replace."""
    home = os.path.realpath(home or os.path.expanduser("~"))
    d = os.path.realpath(folder)
    uid = os.getuid()
    while True:
        try:
            st = os.stat(d)
        except OSError as e:
            return f"the folder {d} could not be checked ({e})"
        writable = st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        if writable == stat.S_IWGRP and st.st_uid == uid and _private_group(st.st_gid):
            writable = 0                # (group-writable, but the group is only this user)
        sticky_root = bool(st.st_mode & stat.S_ISVTX) and st.st_uid == 0
        if st.st_uid not in (uid, 0) or (writable and not sticky_root):
            return (f"the folder {d} can be changed by other users, so BeamNG.Earth will not replace the AppImage "
                    f"there by itself. Download the new version from {RELEASES_URL}")
        if d == home or d == os.path.dirname(d):
            return None
        d = os.path.dirname(d)


def _same(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _mounted_from(appdir, mountinfo="/proc/self/mountinfo"):
    """The file the runtime mounted at appdir (the mount's source, when that is a regular file), or None."""
    if not appdir:
        return None
    want = os.path.realpath(appdir)
    try:
        with open(mountinfo, encoding="utf-8", errors="replace") as f:
            for line in f:
                left, sep, right = line.partition(" - ")
                parts, rest = left.split(), right.split()
                if sep and len(parts) > 4 and len(rest) > 1 and parts[4].replace("\\040", " ") == want \
                        and os.path.isabs(rest[1]) and os.path.isfile(rest[1]):
                    return rest[1]
    except OSError:
        pass
    return None


def meta_dir():
    """The folder for the update notes (Linux): the app's data folder."""
    if META_DIR:
        return META_DIR
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import apppaths
        return apppaths.data_dir()
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth")


def _note_file(name, path):
    """Where the note name of the packaged file at path is. Windows: beside the .exe, as before (installs stay
    independent). Elsewhere: in the data folder, keyed by the file's real path (two AppImages do not clash)."""
    if IS_WIN:
        return os.path.join(os.path.dirname(os.path.abspath(path)), name)
    key = hashlib.sha256(os.path.realpath(path).encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return os.path.join(meta_dir(), f"{name[:-5]}-{key}.json")


def _valid_note(name, d):
    """Whether d is a well-formed note of kind name (the schema of what download()/drop_staged wrote)."""
    if not isinstance(d, dict) or not isinstance(d.get("version"), str):
        return False
    if name == STAGED:
        n = d.get("path")
        return (isinstance(n, str) and n and "/" not in n and "\\" not in n and isinstance(d.get("sha256"), str)
                and len(d["sha256"]) == 64)
    return name == BLOCKED and isinstance(d.get("by", ""), str)


def _migrate_note(name, path):
    """Linux: the note of the old kind beside the file moved into the data folder, once: only a regular file (not a
    link) of the right shape, written atomically, and the old one deleted only after that worked. A note already in the
    new place, a bad one, a failed write, a stray .tmp: the old entries are left alone."""
    if IS_WIN:
        return
    old = os.path.join(os.path.dirname(os.path.abspath(path)), name)
    new = _note_file(name, path)
    try:
        st = os.lstat(old)
    except OSError:
        return
    if not stat.S_ISREG(st.st_mode) or st.st_size > 1 << 16 or os.path.exists(new):
        return
    try:
        with open(old, "rb") as f:
            raw = f.read(1 << 16)
        d = json.loads(raw.decode("utf-8"))
        if not _valid_note(name, d):
            return
        os.makedirs(os.path.dirname(new), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".note-", suffix=".tmp", dir=os.path.dirname(new))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            os.link(tmp, new)               # (fails when the name exists: nothing overwritten)
        finally:
            _remove(tmp)
    except (OSError, ValueError):
        return
    _remove(old)


def _write_note(name, path, data):
    new = _note_file(name, path)
    os.makedirs(os.path.dirname(new), exist_ok=True)
    tmp = new + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, new)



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


def _check_url(url):
    """UpdateError unless url is https on one of ALLOWED_HOSTS (port 443, no credentials)."""
    p = urlsplit(str(url))
    try:
        port = p.port
    except ValueError:
        port = -1
    if p.scheme != "https" or (p.hostname or "").lower() not in ALLOWED_HOSTS or port not in (None, 443) or p.username:
        raise UpdateError(f"the update was redirected somewhere that is not GitHub's ({p.hostname or '?'})")


class _GuardRedirect(urllib.request.HTTPRedirectHandler):
    """Every hop is checked before it is followed, not after the chain ended on an allowed host."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(req, timeout):
    """The response of req (a context manager), the request and each redirect hop checked against ALLOWED_HOSTS."""
    _check_url(req.full_url)
    opener = urllib.request.build_opener(_GuardRedirect, urllib.request.HTTPSHandler(context=netfetch.windows_ssl_context()))
    return ioprofiler.urlopen(req, timeout=timeout, opener=opener)


def _get_json(net, url):
    with net.session(url, kind="demand") as s:
        req = urllib.request.Request(url, headers={**s.headers, "Accept": "application/vnd.github+json"})
        with _open(req, 30) as resp:
            _check_url(resp.geturl())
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


OFFER_CHANGED = "The available BeamNG.Earth version changed. Review the current update and try again."


class UpdateOfferChanged(UpdateError):
    """The release no longer matches the version offered for confirmation."""


def download(net, current, path=None, progress=None, *, expected_version=None):
    """Download the latest release's file for the packaged app at path (default: this one) and install it. Linux: the
    AppImage is replaced in place (the verified real path is returned). Windows: the new file is put beside the running
    one and staged. Returns (version, the new file's path). progress(done bytes, total bytes) is called as it goes.
    Raises UpdateError (no newer release, a source copy, no matching asset, a bad download, a file that is not the
    running AppImage)."""
    path = path or packaged_path()
    if not path:
        raise UpdateError("this copy runs from source: update it with git pull")
    suffix = asset_suffix(path)
    if not suffix:
        raise UpdateError(not_packaged_message(path))
    real = None
    if suffix == ".AppImage" and not IS_WIN:
        real, st = verified_appimage()
        if os.path.realpath(path) != real:
            raise UpdateError(f"BeamNG.Earth is not sure which file is the AppImage (seen: {path} and {real})")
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
    if expected_version is not None and version != expected_version:
        raise UpdateOfferChanged(OFFER_CHANGED)
    if not updates.newer(version, current):
        raise UpdateError(f"already up to date ({current})")
    if real:
        return version, _replace_in_place(net, url, size, digest, real, st, progress)
    folder = os.path.dirname(os.path.abspath(path))
    dest = os.path.join(folder, name)
    if os.path.abspath(dest) == os.path.abspath(path):
        raise UpdateError("the new file has this file's name")
    if not (os.path.exists(dest) and sha256_of(dest) == digest):
        part = dest + ".part"
        try:
            with open(part, "wb") as f:
                _stream(net, url, size, digest, f, progress)
        except BaseException:
            _remove(part)
            raise
        os.replace(part, dest)
        note_downloaded(dest)
    if suffix == ".AppImage":
        os.chmod(dest, 0o755)
    _write_note(STAGED, path, {"version": version, "path": name, "sha256": digest})
    return version, dest


def _stream(net, url, size, digest, f, progress):
    """Download url into the open binary file f, hashing as it is written; UpdateError (nothing kept by the caller) when
    the size or the SHA-256 digest is not the release's."""
    h = hashlib.sha256()
    done = 0
    try:
        with net.session(url, kind="demand") as s:
            req = urllib.request.Request(url, headers=s.headers)
            with _open(req, 60) as resp:
                _check_url(resp.geturl())
                s.status = resp.status
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    s.nbytes = done
                    if progress:
                        progress(done, size)
        f.flush()
    except UpdateError:
        raise
    except (netfetch.FetchError, OSError) as e:
        raise UpdateError(f"the download failed ({e})") from e
    if (size and done != size) or h.hexdigest() != digest:
        raise UpdateError("the downloaded file did not match GitHub's checksum (deleted)")


def _replace_in_place(net, url, size, digest, real, st, progress):
    """Linux: the running AppImage's verified file (real, lstat st) replaced by the checked download. The parent folder
    is opened once and every step is relative to it (a swapped folder cannot redirect it); the temp file is created
    exclusively under a name of our own and written, hashed and fchmod'ed through that one descriptor (0600 until the
    digest matched, then 0755); the rename publishes it onto the same name, after the temp name and the target are
    seen to be the same files as before. The running process keeps the old inode."""
    folder, base = os.path.split(real)
    problem = folder_problem(folder)
    if problem:
        raise UpdateError(problem)
    try:
        dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        raise UpdateError(f"the folder {folder} could not be opened ({e})") from e
    try:
        if not os.access(folder, os.W_OK):
            raise UpdateError(f"the folder {folder} is not writable, so the AppImage cannot be replaced there. "
                              "Download the new version from the releases page.")
        try:        # (held open until the rename: its inode number cannot be reused by a file swapped in meanwhile)
            tfd = os.open(base, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        except OSError as e:
            raise UpdateError(f"the AppImage file {base} could not be opened ({e})") from e
        try:
            held = os.fstat(tfd)
            want = os.environ.get(APP_ID_ENV)
            if (held.st_dev, held.st_ino) != (st.st_dev, st.st_ino) or not stat.S_ISREG(held.st_mode) or \
                    (want and want != f"{held.st_dev}:{held.st_ino}"):
                raise UpdateError("the AppImage file changed since BeamNG.Earth started. Close the game and start "
                                  "BeamNG.Earth again from your AppImage.")
            _replace_pinned(net, url, size, digest, folder, base, dfd, tfd, progress)
        finally:
            os.close(tfd)
    finally:
        os.close(dfd)
    return real


def _same_file(a, b):
    return (a.st_dev, a.st_ino, a.st_ctime_ns) == (b.st_dev, b.st_ino, b.st_ctime_ns) and stat.S_ISREG(b.st_mode)


def _replace_pinned(net, url, size, digest, folder, base, dfd, tfd, progress):
    """The download, checked, staged in the pinned folder and renamed over base, given the folder fd and an fd held on the
    target (_replace_in_place)."""
    if True:
        clean_leftovers(os.path.join(folder, base), dfd)
        name = PART_PREFIX + secrets.token_hex(8) + ".part"
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        except OSError as e:
            raise UpdateError(f"the update could not be saved in {folder} ({e})") from e
        try:
            try:
                with os.fdopen(fd, "wb", closefd=False) as f:
                    _stream(net, url, size, digest, f, progress)
                os.fchmod(fd, 0o755)                # (only now: the digest matched)
                os.fsync(fd)
                if not _same_file(os.fstat(fd), os.stat(name, dir_fd=dfd, follow_symlinks=False)):
                    raise UpdateError("the update's temporary file was replaced while it was written (deleted)")
                if not _same_file(os.fstat(tfd), os.stat(base, dir_fd=dfd, follow_symlinks=False)):
                    raise UpdateError("the AppImage file changed while the update was downloaded (nothing replaced). "
                                      "Close the game and start BeamNG.Earth again from your AppImage.")
                os.replace(name, base, src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                try:
                    os.unlink(name, dir_fd=dfd)
                except OSError:
                    pass
                raise
        except OSError as e:
            raise UpdateError(f"the update could not replace {base} ({e})") from e
        finally:
            os.close(fd)


def clean_leftovers(path, dfd=None):
    """Delete the temp files of an interrupted update beside the AppImage at path: regular files of ours (the prefix,
    this user as owner). Never fails."""
    try:
        folder = os.path.dirname(os.path.realpath(path))
        names = os.listdir(dfd if dfd is not None else folder)
        for n in names:
            if not (n.startswith(PART_PREFIX) and n.endswith(".part")):
                continue
            kw = {"dir_fd": dfd} if dfd is not None else {}
            p = n if dfd is not None else os.path.join(folder, n)
            st = os.stat(p, follow_symlinks=False, **kw)
            if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid():
                os.unlink(p, **kw)
    except (OSError, AttributeError):
        pass



def staged(current, path=None):
    """The downloaded newer copy to start instead of this one (its path), or None. Checked again by its digest; the
    note is removed when that file is gone or changed (kept when it is not newer: the new copy itself reads it, and the
    old one, started again from the player's shortcut, still hands over)."""
    path = path or packaged_path()
    if not path:
        return None
    folder = os.path.dirname(os.path.abspath(path))
    _migrate_note(STAGED, path)
    note = _note_file(STAGED, path)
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
    _migrate_note(STAGED, path)
    note = _note_file(STAGED, path)
    if blocked_by:
        try:
            with open(note, encoding="utf-8") as f:
                version = str(json.load(f)["version"])
            _write_note(BLOCKED, path, {"version": version, "by": str(blocked_by)})
        except (OSError, ValueError, KeyError, TypeError):
            pass
    _remove(note)


def blocked(path=None):
    """{"version", "by"} of the newest downloaded version Windows would not start (drop_staged), or None."""
    path = path or packaged_path()
    if not path:
        return None
    try:
        _migrate_note(BLOCKED, path)
        with open(_note_file(BLOCKED, path), encoding="utf-8") as f:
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
