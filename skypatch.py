"""The sky's distance haze from above the atmosphere (the 3D map from orbit; the user, 2026-11-07: "fix the rendering
so i can zoom out as far as the apple map screenshots").

BeamNG.drive's sky (shaders/common/sky/RenderSkyRayMarching.h.hlsl, RenderCameraVolumePS: the camera volume, the
aerial perspective objects are hazed with) returns float4(0, 0, 0, 1) for a camera above the top of the atmosphere
along every ray that has not reached the atmosphere yet. Its alpha is the fog amount (skyFog.h.hlsl: transmittance =
1 - alpha), so every object seen from space was multiplied by 0: black (sky-high-altitude-facts: "camera at/above the
shell top draws objects BLACK"). No air on the way is no haze: float4(0, 0, 0, 0). Seen in game 2026-11-07: from
245 mi up with the normal 100 km atmosphere, black before, the ground lit after.

The game reads its sky shaders from its own folder, not through mods (a patched copy in our mod changed nothing), so
the launcher patches the game's file in place: the original kept first (backup_dir, by its hash), only the exact two
lines changed, nothing done to code we do not know (a game update's own file is patched again at the next start, or
left alone if it changed). restore() puts the original back. A flag file in our mod tells horizon.lua that the
atmosphere needs no raising any more.
"""
import errno
import hashlib
import os
import secrets
import stat
import tempfile

SHADER = "shaders/common/sky/RenderSkyRayMarching.h.hlsl"
FLAG = "lua/ge/extensions/beamngEarth/skypatch_flag.lua"     # (the mod's horizon.lua: the shell stays as it is)
FLAG_TEXT = "-- written by the launcher's skypatch.py: the game's sky shader is patched\nreturn true\n"
FUNC = "float4 RenderCameraVolumePS(GeometryOutput Input)"
OLD = "return float4(0.0, 0.0, 0.0, 1.0);"
NEW = "return float4(0.0, 0.0, 0.0, 0.0); // BeamNG.Earth skypatch.py: no air on the way, no haze (alpha = fog)"
MARK = "BeamNG.Earth skypatch.py"
# the compute shader that includes it gets a marker line: the game's compiled-shader cache (temp/shaders/shaders.vk.db)
# is keyed by that file's own text, and with it unchanged the old build of the include was used (black again on a
# clean start, 2026-11-07)
MAIN = "shaders/common/sky/skyCameraVolume.hlsl"
MAIN_MARK = "// BeamNG.Earth skypatch.py: its include RenderSkyRayMarching.h.hlsl is patched (no haze from above the air)\n"
# copies an earlier version of this put in our mod (the game never read them): removed
OLD_MOD_FILES = (SHADER, "shaders/common/sky/skyCameraVolume.hlsl")


def patched(text):
    """The shader's text with the camera volume's two above-the-atmosphere returns fixed, or None when the function
    or those exact two lines are not there (another game version: left alone)."""
    i = text.find(FUNC)
    if i < 0:
        return None
    j = text.find("\n}", i)                 # (the function's closing brace at the line start)
    if j < 0:
        return None
    body = text[i:j]
    if body.count(OLD) != 2:
        return None
    return text[:i] + body.replace(OLD, NEW) + text[j:]


def unpatched(text):
    """The original text of a patched shader (the two lines back), or None when text is not ours."""
    return text.replace(NEW, OLD) if text.count(NEW) == 2 else None


READ_MAX = 16 << 20                 # a shader over this is not read (they are KB)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def _read_regular(path, limit, tail=0, dir_fd=None):
    """(head, tail): up to `limit` bytes from the start of a regular file and, with tail, up to `tail` bytes from
    its end past the head; None for anything but a regular file. Never blocks on a FIFO (opened O_NONBLOCK, then
    fstat; Windows has no FIFOs in the file system, a stat first), never reads without a bound. With dir_fd, path is
    one name in that open folder and never a link (O_NOFOLLOW). OSError raised."""
    if os.name == "nt" and not stat.S_ISREG(os.stat(path).st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0) | _CLOEXEC
    if dir_fd is None:
        fd = os.open(path, flags)
    else:
        fd = os.open(path, flags | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None

        def read(n):
            out = b""
            while len(out) < n:
                b = os.read(fd, min(n - len(out), 1 << 20))
                if not b:
                    break
                out += b
            return out

        head = read(limit)
        end = b""
        if tail and len(head) == limit:
            size = os.fstat(fd).st_size
            if size > limit:
                os.lseek(fd, max(limit, size - tail), os.SEEK_SET)
                end = read(tail)
        return head, end
    finally:
        os.close(fd)


def _read_text(path):
    """A shader's whole text (utf-8, newlines as they are); OSError for anything but a regular file under READ_MAX."""
    got = _read_regular(path, READ_MAX + 1)
    if got is None or len(got[0]) > READ_MAX:
        raise OSError(errno.EINVAL, "not a regular file of a shader's size", path)
    return got[0].decode("utf-8")


_FD_OK = (os.rename in os.supports_dir_fd and os.stat in os.supports_dir_fd and os.unlink in os.supports_dir_fd
          and os.mkdir in os.supports_dir_fd and os.open in os.supports_dir_fd and os.listdir in os.supports_fd
          and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"))


def _fd_ok():
    """The descriptor-relative calls are there (Linux, macOS; not Windows). (os.replace shares os.rename's code and
    its src_dir_fd / dst_dir_fd, but only os.rename is listed in supports_dir_fd.)"""
    return _FD_OK


TMP_SUFFIX = ".bnge-tmp"


def _write(path, text):
    """path's new text, atomically: a new temporary file of our own beside it (O_CREAT | O_EXCL: never an existing
    file or a link opened and truncated) renamed over it (a rename replaces a link at path, never writes through it);
    the file's permissions kept, set through the temporary file's descriptor (never a chmod by name). POSIX: the
    folder opened once, the create, the rename and the check relative to it (_write_at). Windows (no dir_fd; not
    run by us, see reset_cache): mkstemp, os.replace by name, as the launcher did before (Windows modes are only
    the read-only bit: left as created)."""
    folder, base = os.path.split(path)
    data = text.encode("utf-8")
    if _fd_ok():
        dfd = os.open(folder or ".", os.O_RDONLY | os.O_DIRECTORY | _CLOEXEC)
        try:
            _write_at(dfd, base, data)
        finally:
            os.close(dfd)
        return
    fd, tmp = tempfile.mkstemp(prefix=base + ".", suffix=TMP_SUFFIX, dir=folder or ".")
    try:
        try:
            _write_all(fd, data)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _write_at(dfd, base, data):
    """POSIX: base in the folder dfd replaced atomically (see _write), every call relative to dfd. After the rename
    the entry at base is read back (itself, never through a link: O_NOFOLLOW; a regular file; bounded) and must
    hold our bytes: an entry put at the temporary name meanwhile (a link) would have been published instead of our
    file; that is an OSError (the caller's 'failed'), never taken as written. (The foreign entry is left: not ours
    to remove. Read back by content, not by inode: inode numbers are not stable on every file system a Steam
    library is on.)"""
    try:
        st = os.stat(base, dir_fd=dfd, follow_symlinks=False)
        mode = stat.S_IMODE(st.st_mode) if stat.S_ISREG(st.st_mode) else None
    except OSError:
        mode = None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC
    for _ in range(100):
        tmp = f"{base}.{secrets.token_hex(6)}{TMP_SUFFIX}"
        try:
            fd = os.open(tmp, flags, 0o600, dir_fd=dfd)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(errno.EEXIST, "no free temporary name", base)
    try:
        try:
            _write_all(fd, data)
            if mode is not None:
                os.fchmod(fd, mode)
            os.replace(tmp, base, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
        got = _read_regular(base, len(data) + 1, dir_fd=dfd)
        if got is None or got[0] != data:
            raise OSError(errno.ESTALE, "another entry was published in its place", base)
    finally:
        os.close(fd)


def _flag(mod_dir, on):
    """Our mod's flag file on / off (never in the way: a failure leaves it as it is)."""
    flag = os.path.join(mod_dir, *FLAG.split("/"))
    try:
        if on:
            try:
                got = _read_regular(flag, 4096)
                if got and got[0] == FLAG_TEXT.encode("utf-8"):
                    return
            except OSError:
                pass
            os.makedirs(os.path.dirname(flag), exist_ok=True)
            _write(flag, FLAG_TEXT)
        elif os.path.isfile(flag):
            os.remove(flag)
    except OSError:
        pass


# The sky's own colour (skyLutSkyP.hlsl) took the camera as max(camPos.z, 50 m) straight over the origin: far from
# the origin on our curved world (the 3D map without moving the origin, the user 2026-11-07: "see if we can fix the
# grey rendering without haveing to rebase") the camera is km under z = 0, so the sky was drawn for 50 m over the
# origin, tilted against the ground and grey. Its place on the planet instead (the camera volume and the sky-view LUT
# already use the whole camera position), at least 50 m over the ground sphere: eyePosWorld (the same shader's fog
# uses it), camPos.xy did not move the horizon (seen in game 2026-11-07, 380 km from the origin).
SKY = "shaders/common/sky/skyLutSkyP.hlsl"
SKY_OLD = "const float3 worldPos = float3(0, 0, max(camPos.z, 50) * 1e-3) + float3(0, 0, Atmosphere.BottomRadius);"
SKY_NEW = ("float3 worldPos = eyePosWorld * 1e-3 + float3(0, 0, Atmosphere.BottomRadius); // " + MARK + ": the camera's own "
           "place on the planet\n    worldPos *= max(length(worldPos), Atmosphere.BottomRadius + 0.05) / "
           "max(length(worldPos), 1e-6);")


# The patch id. The compute shader's marker line carries a random id, written new BEFORE any game shader file is
# written by apply(): the text of the three files (cache_key) is then one no cache was ever certified for, in any
# user folder, whatever happens next (a later write failing, a kill, Steam's repair and a second patch, restore() and
# a second patch, an earlier launcher's patch without an id). Nothing has to be remembered or cleared elsewhere.
_MAIN_HEAD = MAIN_MARK[:-1]
_ID_OPEN, _ID_LEN = " [patch ", 16


def _main_line(token):
    return f"{_MAIN_HEAD}{_ID_OPEN}{token}]\n"


def _main_split(text):
    """(id, rest) of the compute shader's text: id None without our marker line (rest the whole text), '' for an
    earlier launcher's line without an id, else the id; rest is the game's own text (every marker line at its
    start taken off: an earlier launcher run in between puts its own line before ours)."""
    first, rest = _main_one(text)
    more = first
    while more is not None:
        more, rest = _main_one(rest)
    return first, rest


def _main_one(text):
    end = text.find("\n")
    if end < 0 or not text.startswith(_MAIN_HEAD):
        return None, text
    tail = text[len(_MAIN_HEAD):end]
    if tail == "":
        return "", text[end + 1:]
    token = tail[len(_ID_OPEN):-1]
    if tail.startswith(_ID_OPEN) and tail.endswith("]") and len(token) == _ID_LEN and \
            all(c in "0123456789abcdef" for c in token):
        return token, text[end + 1:]
    return None, text


def _game_path(game_dir, rel):
    return os.path.join(game_dir, *rel.split("/"))


def _backup(backup_dir, stem, text):
    os.makedirs(backup_dir, exist_ok=True)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    _write(os.path.join(backup_dir, f"{stem}.{digest}.hlsl"), text)


def apply(game_dir, mod_dir, backup_dir, user_dir=None, running=None, cache=None):
    """Patch the game's shaders in place (originals kept in backup_dir) and set our mod's flag: 'patched' (a game
    file written this start), 'current' (patched already), 'skipped' (no game folder or file, or code we do not
    know: the flag removed) or 'failed' (a game file could not be written). Then the game's shader caches
    (reset_cache; its outcome into the dict cache): set aside once per patch id when the state is 'patched' or
    'current', else only a record that is not this copy's removed. running: a callable, False only when the game is
    known closed. (The shader files are written while a game runs too: each a whole-file rename, so the game reads
    the old text or the new; the caches wait for a start with the game closed.)"""
    state = _apply(game_dir, mod_dir, backup_dir)
    out = reset_cache(game_dir, user_dir, running, "certify" if state in ("patched", "current") else "forget")
    if cache is not None:
        cache.update(out)
    return state


def _apply(game_dir, mod_dir, backup_dir):
    for rel in OLD_MOD_FILES:
        p = os.path.join(mod_dir, *rel.split("/"))
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass
    try:
        src = _game_path(game_dir, SHADER)
        text = _read_text(src)
    except (OSError, TypeError, UnicodeDecodeError):
        _flag(mod_dir, False)
        return "skipped"
    need = unpatched(text) is None
    new = patched(text) if need else None
    if need and new is None:
        _flag(mod_dir, False)
        return "skipped"
    sky_path = _game_path(game_dir, SKY)
    try:
        sky_text = _read_text(sky_path)
    except (OSError, UnicodeDecodeError):
        sky_text = None                         # (not there: the camera volume alone)
    need_sky = sky_text is not None and SKY_NEW not in sky_text and sky_text.count(SKY_OLD) == 1
    main_path = _game_path(game_dir, MAIN)
    try:
        token, rest = _main_split(_read_text(main_path))
    except (OSError, UnicodeDecodeError):
        _flag(mod_dir, not need)
        return "failed"
    if token and not need and not need_sky:
        _flag(mod_dir, True)
        return "current"
    # a game file is written this start: the new patch id first (see above); without it nothing else is written
    try:
        _write(main_path, _main_line(secrets.token_hex(_ID_LEN // 2)) + rest)
    except OSError:
        _flag(mod_dir, not need)
        return "failed"
    if need:
        try:
            _backup(backup_dir, "RenderSkyRayMarching", text)
            _write(src, new)
        except OSError:
            _flag(mod_dir, False)
            return "failed"
    _flag(mod_dir, True)                        # (the camera volume is patched, whatever the sky's colour does)
    if need_sky:
        try:
            _backup(backup_dir, "skyLutSkyP", sky_text)
            _write(sky_path, sky_text.replace(SKY_OLD, SKY_NEW))
        except OSError:
            return "failed"                     # (reported; the id is new already, so no cache stays certified)
    return "patched"


def restore(game_dir, mod_dir=None, user_dir=None, running=None):
    """The game's original shaders back (our lines undone) and our flag removed: 'restored', 'original' (not
    patched) or 'failed'. The caches built from the patched shaders are set aside (only with the game known closed)
    and their record removed; a later patch has a new id either way."""
    if mod_dir:
        _flag(mod_dir, False)
    changed = False
    try:
        main_path = _game_path(game_dir, MAIN)
        token, rest = _main_split(_read_text(main_path))
        if token is not None:
            _write(main_path, rest)
    except (OSError, TypeError, UnicodeDecodeError):
        pass                                    # (as before: the marker line alone does not fail a restore)
    try:
        sky_path = _game_path(game_dir, SKY)
        sky_text = _read_text(sky_path)
        if SKY_NEW in sky_text:
            _write(sky_path, sky_text.replace(SKY_NEW, SKY_OLD))
            changed = True
    except (OSError, TypeError, UnicodeDecodeError):
        pass
    try:
        src = _game_path(game_dir, SHADER)
        old = unpatched(_read_text(src))
        if old is not None:
            _write(src, old)
            changed = True
    except (OSError, TypeError, UnicodeDecodeError):
        return "failed"
    if not changed:
        return "original"
    reset_cache(game_dir, user_dir, running, "aside")
    return "restored"


# The game's compiled-shader caches in the user folder's temp/shaders, one set per graphics API (listed on a Windows test
# PC and on Linux, 2026-12-02): it keeps serving the old build of the camera volume from them after the patch (tq249: a
# shaders.d3d12.db written days after the patch still drew objects black above the atmosphere on D3D12; moving it aside
# fixed it). Exactly these names (in any case: Wine's lookups ignore it) are set aside, inside temp/shaders.
CACHE_DIR = "temp/shaders"
CACHE_FILES = ("shaders.db",                                    # DirectX 11
               "shaders.d3d12.db", "pipelinecache.d3d12.db",    # DirectX 12
               "shaders.vk.db", "pipelinecache.vk.db")          # Vulkan
OLD_SUFFIX = ".bnge-old"                 # the copy set aside (one generation: the next one replaces it)
# "Done" is a file INSIDE temp/shaders holding the key of the reset (cache_key), read and created only through the
# descriptor of the folder whose caches were set aside: the record and the caches it speaks for are one directory.
# Another folder at the same path later (moved aside and replaced, a restored backup, a link) has no record, or the
# one that came with its own caches.
RECORD = "bnge-sky-reset"
RECORD_MAX = 256


def game_build(game_dir):
    """'0.40.6.0 (buildbot 312033)' from the game's integrity.json (its head and its tail: the file is ~2 MB), or ''."""
    import re
    try:
        got = _read_regular(os.path.join(game_dir, "integrity.json"), 4096, tail=4096)
    except (OSError, TypeError):
        return ""
    if got is None:
        return ""
    head, tail = got
    tail = tail or head                     # (a file under 4 KB: all of it in head)
    v = re.search(rb'"version"\s*:\s*"([^"\\]{1,40})"', tail)
    b = re.search(rb'"buildinfo"\s*:\s*"(buildbot \d+)', head)
    out = v.group(1).decode("ascii", "replace") if v else ""
    if b:
        out = f"{out} ({b.group(1).decode('ascii', 'replace')})".strip()
    return out


API_NAMES = {"dx11": "DirectX 11", "dx12": "D3D12", "vk": "Vulkan"}


def graphics_api(user_dir, gfx=""):
    """The renderer for the diagnostics line: the launcher's --gfx, else the device the game's last log created, or
    'unknown' (nothing sent anywhere)."""
    if gfx:
        return f"{API_NAMES.get(gfx, gfx)} (--gfx)"
    try:
        got = _read_regular(os.path.join(user_dir, "beamng.log"), 1 << 20, tail=1 << 20)
    except (OSError, TypeError):
        return "unknown"
    found = []
    for text in (got or ()):                # (its first MiB and its last: the newest device line wins)
        for line in text.split(b"\n"):
            name = _gfx_device(line)
            if name:
                found.append(name)
    return f"{found[-1].decode('ascii', 'replace')} (last run)" if found else "unknown"


_GFX_PREFIX = b"Attempting to create GFX device "
_GFX_NAME = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 ")


def _gfx_device(line):
    """The renderer in one log line ('... GFX device 0: NVIDIA GeForce RTX 3060 (D3D12) [with output ...]'): the
    first '(' 1-20 letters, digits or spaces ')' after the first 'device N: ' that is followed by '[' or the line's
    end, or None. Linear in the line (Codex r249b: the regex this replaces rescanned the rest of a malformed line
    once per repeated prefix); every '(' is looked at once, its name at most 21 bytes on."""
    line = line.rstrip(b"\r")
    n = len(line)
    i = line.find(_GFX_PREFIX)
    while i >= 0:
        j = i + len(_GFX_PREFIX)
        k = j
        while k < n and 48 <= line[k] <= 57:
            k += 1
        if k > j and line[k:k + 2] == b": ":
            break
        i = line.find(_GFX_PREFIX, j)
    else:
        return None
    p = line.find(b"(", k + 2)
    while p >= 0:
        q = p + 1
        while q < n and q - p <= 21 and line[q] in _GFX_NAME:
            q += 1
        if q < n and line[q] == 41 and 1 <= q - p - 1 <= 20:        # ')'
            r = q + 1
            while r < n and line[r] in b" \t\x0b\x0c":
                r += 1
            if r == n or line[r] == 91:                             # '[' or the line's end
                return line[p + 1:q]
        p = line.find(b"(", p + 1)
    return None


def cache_key(game_dir):
    """What a reset is once per: the text of the three sky shaders as they are now (the compute shader's line holds
    the patch id, new with every write of a game file) and the game's build."""
    h = hashlib.sha256(b"skypatch cache reset 4\0")
    h.update(game_build(game_dir).encode("utf-8") + b"\0")
    for rel in (SHADER, MAIN, SKY):
        try:
            got = _read_regular(_game_path(game_dir, rel), READ_MAX)
            h.update(b"file\0" + got[0] if got else b"none")
        except (OSError, TypeError):
            h.update(b"none")
        h.update(b"\0")
    return h.hexdigest()[:32]


class Refused(Exception):
    """A link where a folder should be, or two folders of one name: left alone."""


_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _CLOEXEC


def _child(fd, part, make):
    """The folder named part (in any case) inside the open folder fd, opened itself (O_NOFOLLOW: never through a
    link); None when there is none and make is False, made when make. Refused for a link, for anything that is not
    a folder and for two entries of that name."""
    names = [n for n in os.listdir(fd) if n.lower() == part]
    if len(names) > 1:
        raise Refused(f"{len(names)} entries named {part} (differing in case): left alone")
    if not names:
        if not make:
            return None
        try:
            os.mkdir(part, dir_fd=fd)
        except FileExistsError:
            pass
        names = [part]
    try:
        return os.open(names[0], _DIR | os.O_NOFOLLOW, dir_fd=fd)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
            raise Refused(f"{names[0]} is a link or not a folder: left alone") from None
        raise


class _Shaders:
    """One user folder's temp/shaders held open for a whole reset: the user folder opened once (the configured
    path, its own links followed), temp and shaders each opened inside the descriptor above; fd is the shaders
    folder (None: not there). Every later call - the record's read, the listing, the checks, the renames, the
    record's removal and creation - is relative to fd: no path is resolved a second time, so all of it happens in
    the one directory that was listed, and nothing is renamed out of it or written through a link."""

    def __init__(self, user_dir, make):
        self.fds, self.fd = [], None
        try:
            fd = os.open(user_dir, _DIR)
            self.fds.append(fd)
            for part in CACHE_DIR.split("/"):
                fd = _child(fd, part, make)
                if fd is None:
                    return
                self.fds.append(fd)
            self.fd = fd
        except BaseException:
            self.close()
            raise

    def close(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds, self.fd = [], None

    def known(self):
        """The entries with a cache file's name, sorted."""
        return sorted(n for n in os.listdir(self.fd) if n.lower() in CACHE_FILES)

    def why_not(self, name):
        """None when name is a plain file whose set-aside slot is free or a plain file; 'gone'; else why not."""
        for n, what in ((name, "not a plain file"), (name + OLD_SUFFIX, f"its {OLD_SUFFIX} is not a plain file")):
            try:
                st = os.stat(n, dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                if n == name:
                    return "gone"
                continue
            if not stat.S_ISREG(st.st_mode):
                return f"{what}: left alone"
        return None

    def set_aside(self, name):
        os.rename(name, name + OLD_SUFFIX, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def record(self):
        """The record's key, or None (none, not a plain file, not readable)."""
        try:
            got = _read_regular(RECORD, RECORD_MAX, dir_fd=self.fd)
        except OSError:
            return None
        return got[0].decode("ascii", "replace").strip() if got else None

    def forget(self):
        """The record removed (or, where it cannot be unlinked, emptied): True when no key is there any more."""
        try:
            os.unlink(RECORD, dir_fd=self.fd)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            pass
        try:
            os.close(os.open(RECORD, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | _CLOEXEC,
                             dir_fd=self.fd))
        except OSError:
            return False
        return self.record() == ""

    def certify(self, key):
        """The record created with key (O_EXCL: the slot was emptied by forget()). No temporary file: a record cut
        short is not the key, which is 'not done'. True when the record holds key now."""
        try:
            fd = os.open(RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC, 0o644, dir_fd=self.fd)
        except FileExistsError:                 # (another launcher's reset at the same time, or an emptied record)
            return self.record() == key
        except OSError:
            return False
        try:
            _write_all(fd, (key + "\n").encode("ascii"))
        except OSError:
            return False
        finally:
            os.close(fd)
        return True


def _err(e):
    return e.strerror or type(e).__name__


WRITTEN = "written again meanwhile (the game ran?): tried again at the next start"


def _alive(running):
    """The game may be running: anything but a plain False from running() (no way to ask, an answer of None for a
    process query that failed, an exception)."""
    if running is None:
        return True
    try:
        return running() is not False
    except Exception:
        return True


def reset_cache(game_dir, user_dir, running=None, mode="certify"):
    """The game's compiled shaders of every graphics API set aside (renamed *.bnge-old inside temp/shaders, the
    previous such copy replaced) so it builds them again from the patched files, once per cache_key.
    {'state': ..., 'moved': [names], 'failed': [(name, error)]}; state 'done' (the folder's record is this key:
    nothing touched), 'reset' (set aside and recorded now), 'running' (the game is or may be running: at the next
    start), 'failed' (reported; at the next start), 'unsupported' (no descriptor-relative file calls here, Windows:
    nothing touched) or 'none' (no user folder; or nothing to do in this mode).

    mode 'certify': the reset and its record. 'forget': only a record that is not this key removed (a copy we did
    not patch is started with this folder: its builds go into the caches, so the earlier copy's record no longer
    speaks for them). 'aside': the caches set aside and the record removed, none written (restore()).

    The order, all on one held folder (_Shaders):
      1. the record read: this key is 'done'. Any other record removed first (not removable: 'failed', nothing
         moved - also what keeps a reset from repeating at every start when no record can be kept).
      2. every cache name checked (a plain file, its slot free or a plain file): any other kind is 'failed' with
         nothing moved (all or nothing).
      3. running() asked (C1): running is 'running', nothing moved.
      4. the renames, nothing else in between.
      5. running() asked again (C2): running is 'running', no record.
      6. the folder listed again (L): a cache name there is 'failed', no record.
      7. the record created.
    Why the record is true, given a running() that sees a live game: a game that read a cache from before the
    renames started before the last rename; if it lives at C2 there is no record; if not, it ended before C2, so
    whatever it wrote back under a cache name is there at L and there is no record. A game started after the last
    rename finds no cache (or one L sees too). C1 is no part of this: it only keeps the renames away from a game
    that runs; no check can exclude a game starting between C1 and a rename (there is no lock the game takes), and
    such a rename is harmless here (the game keeps its open file, the entry stays inside the folder, steps 5-6 keep
    the record away). What running() cannot see (another PID namespace, a process not started yet) is not covered."""
    out = {"state": "none", "moved": [], "failed": []}
    if not user_dir:
        return out
    if not _fd_ok():
        out["state"] = "unsupported"
        return out
    key = cache_key(game_dir)
    try:
        tree = _Shaders(user_dir, make=mode == "certify")
    except FileNotFoundError:                   # (no user folder: nothing of the game's to set aside, no record)
        return out
    except (Refused, OSError) as e:
        out["state"], out["failed"] = "failed", [(CACHE_DIR, str(e) if isinstance(e, Refused) else _err(e))]
        return out
    try:
        out["state"] = _reset(tree, key, running, mode, out["moved"], out["failed"])
    except OSError as e:                        # (a listing or a check failed: reported, never "no caches")
        out["failed"].append((CACHE_DIR, _err(e)))
        out["state"] = "failed"
    finally:
        tree.close()
    return out


def _reset(tree, key, running, mode, moved, failed):
    if tree.fd is None:
        return "none"
    if mode != "aside" and tree.record() == key:
        return "done" if mode == "certify" else "none"
    if not tree.forget():
        failed.append((RECORD, "an earlier reset's record could not be removed"))
        return "failed"
    if mode == "forget":
        return "none"
    names = tree.known()
    for name in names:
        why = tree.why_not(name)
        if why not in (None, "gone"):
            failed.append((name, why))
    if failed:
        return "failed"
    if _alive(running):                         # C1
        return "running"
    for name in names:
        try:
            tree.set_aside(name)
            moved.append(name)
        except FileNotFoundError:
            pass
        except OSError as e:
            failed.append((name, _err(e)))
    if _alive(running):                         # C2
        return "running"
    bad = [n for n, _ in failed]
    failed += [(n, WRITTEN) for n in tree.known() if n not in bad]      # L
    if failed:
        return "failed"
    if mode == "certify" and not tree.certify(key):
        failed.append((RECORD, "the reset's record could not be written"))
        return "failed"
    return "reset"


WINDOWS_HINT = ("the game's old shader caches are not set aside on this system (Windows: not enabled yet); if cars or "
                "the ground are black from above the atmosphere, close BeamNG.drive and delete the .db files in "
                "temp/shaders of its user folder")


def cache_line(cache):
    """The launcher's line for a reset (names only), or '' when there is nothing to say."""
    st = (cache or {}).get("state")
    moved = ", ".join(cache.get("moved") or []) if cache else ""
    if st == "reset":
        return (f"old shader caches set aside: {moved}" if moved else "no old shader caches to set aside") + \
            " (the game builds its shaders again once: the first start may take a minute longer)"
    if st == "failed":
        bad = ", ".join(f"{n} ({e})" for n, e in cache.get("failed") or [])
        return (f"could not set aside {bad}" + (f" (set aside: {moved})" if moved else "") +
                "; tried again at the next start (close BeamNG.drive first)")
    if st == "running":
        return "old shader caches set aside at the next start with the game closed"
    if st == "unsupported":
        return WINDOWS_HINT
    return ""
