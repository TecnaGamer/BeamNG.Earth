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
          and os.open in os.supports_dir_fd and os.scandir in os.supports_fd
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
    where reset_cache is 'unsupported'): mkstemp, os.replace by name, as the launcher did before (Windows modes are only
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


# The patch id. The compute shader's marker line carries a random id, written new BEFORE any other game shader file
# by apply(), in the game's patched copy only (nothing about it is kept anywhere else). The compute shader's text then
# differs from every earlier build of it: a renderer whose compiled-shader cache keys on that text builds the sky again
# by itself. Which renderers do is not known (the game test in tq259-skypatch-c0.md); nothing here relies on it.
_MAIN_HEAD = MAIN_MARK[:-1]
_ID_OPEN, _ID_LEN = " [patch ", 16


def _main_line(token):
    return f"{_MAIN_HEAD}{_ID_OPEN}{token}]\n"


def _main_split(text):
    """(id, rest) of the compute shader's text: id None without our marker line (rest the whole text), '' for an
    earlier launcher's line without an id, else the id; rest is the game's own text (every marker line at its
    start taken off: an earlier launcher run in between puts its own line before ours). Linear in the text: one
    offset moves forward, nothing is sliced again per line (r249d: a file of marker lines was quadratic)."""
    first, pos = None, 0
    while True:
        token, nxt = _main_one(text, pos)
        if token is None:
            return first, text[pos:]
        if first is None:
            first = token
        pos = nxt


def _main_one(text, pos):
    """(token, offset after the line) for a marker line at pos, else (None, pos)."""
    if not text.startswith(_MAIN_HEAD, pos):
        return None, pos
    end = text.find("\n", pos)
    if end < 0:
        return None, pos
    tail = text[pos + len(_MAIN_HEAD):end]
    if tail == "":
        return "", end + 1
    token = tail[len(_ID_OPEN):-1]
    if tail.startswith(_ID_OPEN) and tail.endswith("]") and len(token) == _ID_LEN and \
            all(c in "0123456789abcdef" for c in token):
        return token, end + 1
    return None, pos


def _game_path(game_dir, rel):
    return os.path.join(game_dir, *rel.split("/"))


def _backup(backup_dir, stem, text):
    os.makedirs(backup_dir, exist_ok=True)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    _write(os.path.join(backup_dir, f"{stem}.{digest}.hlsl"), text)


def apply(game_dir, mod_dir, backup_dir):
    """Patch the game's shaders in place (originals kept in backup_dir) and set our mod's flag: 'patched' (a game
    file written this start), 'current' (patched already), 'skipped' (no game folder or file, or code we do not
    know: the flag removed) or 'failed' (a game file could not be written). The game's shader caches are never
    touched here (tq259 C0: stale_caches tells, reset_cache moves them only when the player asks). (The shader files
    are written while a game runs too, as before: each a whole-file rename, so the game reads the old text or the
    new.)"""
    return _apply(game_dir, mod_dir, backup_dir)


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
            return "failed"
    return "patched"


def restore(game_dir, mod_dir=None):
    """The game's original shaders back (our lines undone) and our flag removed: 'restored', 'original' (not
    patched) or 'failed'. The caches are not touched (stale_caches / reset_cache, as after a patch)."""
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
    return "restored"


# The game's compiled-shader caches in the user folder's temp/shaders, one set per graphics API (listed on a Windows test
# PC and on Linux, 2026-12-02): it keeps serving the old build of the camera volume from them after the patch (tq249: a
# shaders.d3d12.db written days after the patch still drew objects black above the atmosphere on D3D12; moving it aside
# fixed it). Exactly these names (in any case: Wine's lookups ignore it) are looked at, and moved only by reset_cache.
CACHE_DIR = "temp/shaders"
CACHE_FILES = ("shaders.db",                                    # DirectX 11
               "shaders.d3d12.db", "pipelinecache.d3d12.db",    # DirectX 12
               "shaders.vk.db", "pipelinecache.vk.db")          # Vulkan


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


class Refused(Exception):
    """Something in temp/shaders that is not left to us (a link, a folder where a file should be, a FIFO, a hard
    link, two names differing in case, too many entries): nothing moved."""


ENTRY_MAX = 4096                    # entries listed in one folder at most (temp/shaders holds a handful)
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NONBLOCK", 0) | _CLOEXEC


def _names(fd):
    """The entry names of the open folder fd, at most ENTRY_MAX (more: Refused, never an unbounded listing)."""
    out = []
    with os.scandir(fd) as it:
        for e in it:
            out.append(e.name)
            if len(out) > ENTRY_MAX:
                raise Refused(f"more than {ENTRY_MAX} entries in a folder: left alone")
    return out


def _child(fd, part):
    """The folder named part (in any case) inside the open folder fd, opened itself (O_NOFOLLOW | O_DIRECTORY: never
    through a link; a FIFO fails ENOTDIR before any wait), or None when there is none. Refused for a link, for
    anything that is not a folder and for two entries of that name. Never creates anything."""
    names = [n for n in _names(fd) if n.lower() == part]
    if len(names) > 1:
        raise Refused(f"{len(names)} entries named {part} (differing in case): left alone")
    if not names:
        return None
    try:
        return os.open(names[0], _DIR | os.O_NOFOLLOW, dir_fd=fd)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
            raise Refused(f"{names[0]} is a link or not a folder: left alone") from None
        raise


class _Shaders:
    """One user folder's temp/shaders held open: the user folder opened once (the configured path, its own links
    followed: the player's folder may live on another drive), temp and shaders each opened inside the descriptor
    above; fd is the shaders folder (None: not there). Every later call - the listing, the lstat checks, the renames
    - is relative to fd: no path is resolved again, nothing leaves the folder, nothing is opened inside it."""

    def __init__(self, user_dir):
        self.fds, self.fd = [], None
        try:
            fd = os.open(user_dir, _DIR)
            self.fds.append(fd)
            for part in CACHE_DIR.split("/"):
                fd = _child(fd, part)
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
        """The entries with a cache file's name, sorted; Refused for two of one name (differing in case)."""
        names = sorted(n for n in _names(self.fd) if n.lower() in CACHE_FILES)
        lower = [n.lower() for n in names]
        dup = sorted({n for n in lower if lower.count(n) > 1})
        if dup:
            raise Refused(f"two entries named {dup[0]} (differing in case): left alone")
        return names

    def lstat(self, name):
        return os.stat(name, dir_fd=self.fd, follow_symlinks=False)


def _err(e):
    return e.strerror or type(e).__name__


def _alive(alive):
    """The game may be running: anything but a plain False from alive() (no way to ask, an answer of None for a
    process query that failed, an exception)."""
    if alive is None:
        return True
    try:
        return alive() is not False
    except Exception:
        return True


def _open_shaders(user_dir, out):
    """_Shaders for user_dir, or None with out['state'] set ('none': no user folder or no temp/shaders; 'refused' /
    'failed' with the reason in out['failed'])."""
    try:
        tree = _Shaders(user_dir)
    except FileNotFoundError:
        return None
    except Refused as e:
        out["state"], out["failed"] = "refused", [(CACHE_DIR, str(e))]
        return None
    except OSError as e:
        out["state"], out["failed"] = "failed", [(CACHE_DIR, _err(e))]
        return None
    if tree.fd is None:
        tree.close()
        return None
    return tree


def stale_caches(game_dir, user_dir, patched_now):
    """Whether the game's shader caches MAY still hold the unpatched sky (tq259 C0: told, never moved by itself).
    READ ONLY: nothing is created, opened, written or renamed in the user folder; folders opened as in _Shaders,
    the listing bounded, cache entries only lstat'ed. {'state': ..., 'names': [...]}: 'may' (cache files there and a
    game shader written this start, or a cache file older than the newest of the three patched shader files), 'none'
    (no cache, or every cache file newer), 'unknown' (temp/shaders or the game files could not be looked at: reason
    in 'why'), 'unsupported' (no descriptor-relative calls: Windows). A hint, never proof either way: a cache
    rewritten after the patch can still hold the old build (a renderer that does not key on the compute shader's
    text), and an old file can hold only other shaders."""
    out = {"state": "none", "names": [], "failed": []}
    if not user_dir:
        return out
    if not _fd_ok():
        out["state"] = "unsupported"
        return out
    tree = _open_shaders(user_dir, out)
    if tree is None:
        if out["state"] != "none":
            out["state"] = "unknown"
        return out
    try:
        found = [(n, tree.lstat(n).st_mtime) for n in tree.known()]
    except (Refused, OSError) as e:
        out["state"], out["failed"] = "unknown", [(CACHE_DIR, str(e) if isinstance(e, Refused) else _err(e))]
        return out
    finally:
        tree.close()
    if not found:
        return out
    if patched_now:
        out["state"], out["names"] = "may", [n for n, _ in found]
        return out
    newest = None
    for rel in (SHADER, MAIN, SKY):
        try:
            m = os.stat(_game_path(game_dir, rel)).st_mtime
        except (OSError, TypeError):
            continue
        newest = m if newest is None else max(newest, m)
    if newest is None:
        out["state"], out["failed"] = "unknown", [("game", "its shader files could not be looked at")]
        return out
    old = [n for n, m in found if m < newest]
    if old:
        out["state"], out["names"] = "may", old
    return out


ASIDE_MARK = ".bnge-old-"           # a moved cache: <name>.bnge-old-<random hex> (dev's set-aside was <name>.bnge-old)


def reset_cache(user_dir, alive):
    """The player's explicit reset (the launcher's --reset-shader-cache): the game's compiled shaders of every
    graphics API moved aside inside temp/shaders, so the game builds them again from the shader files.
    {'state': ..., 'moved': [(name, new name)], 'failed': [(name, why)]}; state 'reset' (every cache file seen was
    moved; also with none there), 'none' (no user folder or no temp/shaders), 'running' (alive() did not answer a
    plain False: nothing moved), 'refused' (a link, FIFO, folder, hard link or two names differing in case where a
    cache file or its folders should be: nothing moved), 'failed' (an error: what was moved is listed) or
    'unsupported' (no descriptor-relative calls: Windows, nothing touched).

    What it does and nothing else: opens the folders (_Shaders), lists temp/shaders once (bounded), lstat's every
    cache-named entry and refuses unless ALL are plain files with one link, asks alive() once, then per file
    renameat(name, name + ASIDE_MARK + random) relative to the held shaders descriptor, the new name checked free
    first (a fresh random name: never replaces an entry, and a rename onto a hard link of the same file cannot
    happen). It never opens, writes, truncates or removes a file, never creates a folder, never leaves temp/shaders.
    It certifies nothing: alive() is a reason to refuse, not a lock (a game started by Steam between the question
    and the renames keeps its open files; what it writes back is a cache the player can reset again). After a
    rename the old name is looked at again: an entry there (written meanwhile) is reported, not hidden."""
    out = {"state": "none", "moved": [], "failed": []}
    if not user_dir:
        return out
    if not _fd_ok():
        out["state"] = "unsupported"
        return out
    tree = _open_shaders(user_dir, out)
    if tree is None:
        return out
    try:
        out["state"] = _reset(tree, alive, out["moved"], out["failed"])
    except Refused as e:
        out["failed"].append((CACHE_DIR, str(e)))
        out["state"] = "refused" if not out["moved"] else "failed"
    except OSError as e:                        # (a listing or a check failed: reported, never "no caches")
        out["failed"].append((CACHE_DIR, _err(e)))
        out["state"] = "failed"
    finally:
        tree.close()
    return out


def _reset(tree, alive, moved, failed):
    names = tree.known()
    for name in names:
        try:
            st = tree.lstat(name)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode):
            failed.append((name, "not a plain file: left alone"))
        elif st.st_nlink != 1:
            failed.append((name, f"a hard link ({st.st_nlink} names): left alone"))
    if failed:
        return "refused"
    if _alive(alive):
        return "running"
    for name in names:
        for _ in range(100):
            dst = f"{name}{ASIDE_MARK}{secrets.token_hex(6)}"
            try:
                tree.lstat(dst)
            except FileNotFoundError:
                break
        else:
            failed.append((name, "no free name to move it to"))
            continue
        try:
            os.rename(name, dst, src_dir_fd=tree.fd, dst_dir_fd=tree.fd)
        except FileNotFoundError:
            continue
        except OSError as e:
            failed.append((name, _err(e)))
            continue
        moved.append((name, dst))
        try:
            tree.lstat(name)
            failed.append((name, "there again right after the move (BeamNG.drive running?)"))
        except FileNotFoundError:
            pass
    return "failed" if failed else "reset"


RESET_FLAG = "--reset-shader-cache"
WINDOWS_HINT = ("if cars or the ground are black from above the atmosphere: close BeamNG.drive and delete the .db "
                "files in temp/shaders of its user folder (the game builds them again; the launcher does not move "
                "them on Windows)")


def stale_line(stale):
    """The launcher's line for stale_caches (names only), or '' when there is nothing to say."""
    st = (stale or {}).get("state")
    if st == "may":
        return (f"old shader caches may still hold the unpatched sky ({', '.join(stale['names'])}): if cars or the "
                f"ground are black from orbit, close BeamNG.drive and start the launcher once with {RESET_FLAG}")
    if st == "unknown":         # (an odd temp/shaders is never passed over in silence: own adversarial pass)
        bad = ", ".join(f"{n} ({e})" for n, e in stale.get("failed") or [])
        return (f"could not look at the old shader caches ({bad}): if cars or the ground are black from orbit, "
                "close BeamNG.drive and delete the .db files in temp/shaders of its user folder")
    if st == "unsupported":
        return WINDOWS_HINT
    return ""


def reset_line(reset):
    """The launcher's line for reset_cache (names only)."""
    st = (reset or {}).get("state")
    moved = ", ".join(n for n, _ in reset.get("moved") or []) if reset else ""
    bad = ", ".join(f"{n} ({e})" for n, e in (reset or {}).get("failed") or [])
    if st == "reset":
        return ((f"shader caches moved aside: {moved}" if moved else "no shader caches to move") +
                f" (the next start builds them again and may take a minute longer; the old copies, *{ASIDE_MARK}*, "
                "can be deleted)")
    if st == "running":
        return "shader caches not moved: BeamNG.drive is or may be running (close it, then try again)"
    if st == "refused":
        return f"shader caches not moved, left alone: {bad}"
    if st == "failed":
        return f"shader caches: could not move {bad}" + (f" (moved: {moved})" if moved else "")
    if st == "unsupported":
        return WINDOWS_HINT
    return "no shader cache folder found (nothing to move)"
