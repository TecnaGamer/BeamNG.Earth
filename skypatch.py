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
# the compute shader that includes it gets a marker line: with that file's text unchanged the old build of the include
# was used (black again on a clean start, 2026-11-07), so the game's compiled-shader cache (temp/shaders/shaders.vk.db)
# seemed keyed by that file's own text; whether any renderer's cache is, is not known (tq259: the game test, unrun)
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
          and os.open in os.supports_dir_fd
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
    folder opened once, the create, the rename and the check relative to it (_write_at). Windows (no dir_fd):
    mkstemp, os.replace by name, as the launcher did before (Windows modes are only the read-only bit: left as created)."""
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
    touched here or anywhere else (tq259 C0-minus: stale_caches only tells; the player deletes them). (The shader files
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
    patched) or 'failed'. The caches are not touched (stale_caches only tells, as after a patch)."""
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
# fixed it). Exactly these names (in any case: Wine's lookups ignore it) are looked at; nothing here moves them.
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


# The hint (tq259 C0-minus, Codex r259-skypatch): READ ONLY. Nothing here creates, opens, writes, renames or removes
# anything in the user folder; the caches are found by listing their folders and looked at with lstat, and what
# that finds changes only the text the launcher prints. Races (the game or the player changing temp/shaders while
# it is listed) change only the hint. The player deletes the files by hand (the launcher's line says which).
ENTRY_MAX = 4096                    # entries listed in one folder at most (temp/shaders holds a handful)


class _Odd(Exception):
    """Something where temp/shaders or a cache file should be that the hint does not look into (a link, a file or
    FIFO for a folder, a cache name that is not a plain file, two names differing only in case, too many
    entries): stale_caches says 'unknown' with it."""


def _entries(path):
    """{lower-case name: [DirEntry, ...]} of the folder at path, at most ENTRY_MAX entries (more: _Odd, never an
    unbounded listing). One opendir (O_DIRECTORY: a FIFO or a file fails ENOTDIR, it never waits); nothing inside
    is opened."""
    out, n = {}, 0
    with os.scandir(path) as it:
        for e in it:
            n += 1
            if n > ENTRY_MAX:
                raise _Odd(f"more than {ENTRY_MAX} entries in {os.path.basename(path) or path}")
            out.setdefault(e.name.lower(), []).append(e)
    return out


def _subfolder(path, part):
    """The folder named part (in any case: Wine's lookups ignore it) in the folder at path, or None when there is
    none; _Odd for a link, anything that is not a folder, or two entries of that name (never descended into)."""
    found = _entries(path).get(part, [])
    if len(found) > 1:
        raise _Odd(f"{len(found)} entries named {part} (differing in case)")
    if not found:
        return None
    e = found[0]
    if e.is_symlink() or not e.is_dir(follow_symlinks=False):
        raise _Odd(f"{e.name} is a link or not a folder")
    return e.path


def _err(e):
    return e.strerror or type(e).__name__


def stale_caches(game_dir, user_dir, patched_now):
    """Whether the game's shader caches in user_dir MAY still hold the unpatched sky: a hint for the launcher's line,
    never proof either way, never a reason to change anything (see above). {'state', 'names', 'newer', 'folder',
    'why'}: 'may' (cache files there - names - and a game shader written this start, or a cache file older than
    the newest of the three patched shader files), 'none' (no cache file; or every one newer than the patch, those
    in 'newer': a cache rewritten after the patch can still hold the old build, which is why the README keeps the
    manual step), 'unknown' (temp/shaders or the game's files could not be looked at: the reason in 'why').
    'folder' is the temp/shaders path looked at (the user folder the launcher found; it is named, not trusted to be
    the one the game opens)."""
    out = {"state": "none", "names": [], "newer": [], "folder": None, "why": ""}
    if not user_dir:
        return out
    out["folder"] = os.path.join(user_dir, *CACHE_DIR.split("/"))
    try:
        path = user_dir
        for part in CACHE_DIR.split("/"):
            path = _subfolder(path, part)
            if path is None:
                return out
        out["folder"] = path
        found = []
        for key, es in sorted(_entries(path).items()):
            if key not in CACHE_FILES:
                continue
            if len(es) > 1:
                raise _Odd(f"two entries named {key} (differing in case)")
            st = es[0].stat(follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode):
                raise _Odd(f"{es[0].name} is not a plain file")
            found.append((es[0].name, st.st_mtime))
    except FileNotFoundError:
        return out
    except _Odd as e:
        out["state"], out["why"] = "unknown", str(e)
        return out
    except OSError as e:
        out["state"], out["why"] = "unknown", _err(e)
        return out
    if not found:
        return out
    if patched_now:
        out["state"], out["names"] = "may", [n for n, _ in found]
        return out
    newest = None
    for rel in (SHADER, MAIN, SKY):
        try:
            m = os.stat(_game_path(game_dir, rel)).st_mtime
        except (OSError, TypeError, ValueError):
            continue
        newest = m if newest is None else max(newest, m)
    if newest is None:
        out["state"], out["why"] = "unknown", "the game's shader files could not be looked at"
        return out
    out["names"] = [n for n, m in found if m < newest]
    out["newer"] = [n for n, m in found if m >= newest]
    if out["names"]:
        out["state"] = "may"
    return out


def _and(names):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def stale_line(stale):
    """The launcher's 'Sky' line for stale_caches, '' when there is nothing to say: the manual step in plain words
    (game closed; which files; which folder). The launcher never deletes them."""
    stale = stale or {}
    st = stale.get("state")
    if st not in ("may", "unknown"):
        return ""
    folder = stale.get("folder") or "temp/shaders in BeamNG.drive's user folder"
    tail = (f" in {folder} (if BeamNG.drive uses another user folder: the same files in its temp/shaders). The game "
            "builds them again, so its next start takes longer once. The launcher never deletes them itself.")
    if st == "may":
        names = stale.get("names") or list(CACHE_FILES)
        return ("the game's old shader caches may still hold the sky from before the patch. If cars or the ground "
                f"are black from orbit: close BeamNG.drive, then delete {_and(names)}" + tail)
    return (f"could not look at the game's shader caches ({stale.get('why') or 'unknown reason'}). If cars or the "
            "ground are black from orbit: close BeamNG.drive, then delete the files named "
            f"{_and(CACHE_FILES)} (only plain files with those names)" + tail)
