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


READ_MAX = 16 << 20                 # a shader or the marker over this is not read (they are KB)


def _read_regular(path, limit, tail=0):
    """(head, tail): up to `limit` bytes from the start of a regular file and, with tail, up to `tail` bytes from
    its end past the head; None for anything but a regular file. Never blocks on a FIFO (opened O_NONBLOCK, then
    fstat; Windows has no FIFOs in the file system, a stat first), never reads without a bound. OSError raised."""
    if os.name == "nt" and not stat.S_ISREG(os.stat(path).st_mode):
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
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


TMP_SUFFIX = ".bnge-tmp"


def _write(path, text):
    """path's new text, atomically: a new temporary file of our own beside it (O_CREAT | O_EXCL: never an existing
    file or a link opened and truncated) renamed over it (a rename replaces a link at path, never writes through it);
    the file's permissions kept, set through the temporary file's descriptor (never a chmod by name, which a link
    swapped in for the temporary name would redirect: Codex r249b). POSIX: the folder opened once and the create,
    the permissions and the rename relative to it. Windows (no dir_fd): mkstemp, the read-only bit through the
    descriptor where Python has os.fchmod (3.13+; else left as created), os.replace by name (Windows modes are only
    that bit; a link there is a replaced entry, never written through)."""
    folder, base = os.path.split(path)
    data = text.encode("utf-8")
    if _fd_ok():
        dfd = os.open(folder or ".", os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
        try:
            _write_at(dfd, base, data)
        finally:
            os.close(dfd)
        return
    try:
        st = os.lstat(path)
        mode = stat.S_IMODE(st.st_mode) if stat.S_ISREG(st.st_mode) else None
    except OSError:
        mode = None
    fd, tmp = tempfile.mkstemp(prefix=base + ".", suffix=TMP_SUFFIX, dir=folder or ".")
    try:
        try:
            _write_all(fd, data)
            if mode is not None and hasattr(os, "fchmod"):
                os.fchmod(fd, mode)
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
    """POSIX: base in the folder dfd replaced atomically (see _write), every call relative to dfd."""
    import secrets
    try:
        st = os.stat(base, dir_fd=dfd, follow_symlinks=False)
        mode = stat.S_IMODE(st.st_mode) if stat.S_ISREG(st.st_mode) else None
    except OSError:
        mode = None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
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
        finally:
            os.close(fd)
        os.replace(tmp, base, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise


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


def _sky_file(game_dir, backup_dir, on, marker_dir=None):
    """skyLutSkyP.hlsl's camera line patched (on) or back: 'done', 'skipped' (not the code we know) or 'failed'."""
    path = os.path.join(game_dir, *SKY.split("/")) if game_dir else None
    try:
        text = _read_text(path)
    except (OSError, TypeError, UnicodeDecodeError):
        return "skipped"
    if on:
        if SKY_NEW in text:
            return "done"
        if text.count(SKY_OLD) != 1:
            return "skipped"
        try:
            os.makedirs(backup_dir, exist_ok=True)
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
            _write(os.path.join(backup_dir, f"skyLutSkyP.{digest}.hlsl"), text)
            _game_write(marker_dir, path, text.replace(SKY_OLD, SKY_NEW))
        except OSError:
            return "failed"
        return "patched"
    if SKY_NEW not in text:
        return "done"
    try:
        _game_write(marker_dir, path, text.replace(SKY_NEW, SKY_OLD))
    except OSError:
        return "failed"
    return "patched"


# The game's compiled-shader caches in the user folder's temp/shaders, one set per graphics API (listed on a Windows test
# PC and on Linux, 2026-12-02): it keeps serving the old build of the camera volume from them after the patch (tq249: a
# shaders.d3d12.db written days after the patch still drew objects black above the atmosphere on D3D12; moving it aside
# fixed it). Exactly these names are set aside, nothing outside temp/shaders (below).
CACHE_DIR = "temp/shaders"
CACHE_FILES = ("shaders.db",                                    # DirectX 11
               "shaders.d3d12.db", "pipelinecache.d3d12.db",    # DirectX 12
               "shaders.vk.db", "pipelinecache.vk.db")          # Vulkan
OLD_SUFFIX = ".bnge-old"                 # the copy set aside (one generation: the next one replaces it)
# once per patched sky: done when this file (in backup_dir: <data dir>/skypatch) holds, for this user folder, the key
# of its last reset (the patched shaders' text, the game's build and the user folder; another build used in the same
# folder since is a new reset); cleared whenever a shader file is written again or restored. A new name: the earlier
# launcher (vk caches only, no marker) did not cover D3D12 / DirectX 11, so every player gets the full set aside once.
RESET_MARKER = "shader-cache-reset.v2"


def _known(name):
    """One of CACHE_FILES in any case (Windows' and Wine's lookups ignore case: Shaders.D3D12.db is the game's
    shaders.d3d12.db; renamed under its own spelling: Codex r249b)."""
    return name.lower() in CACHE_FILES
RESET_KEEP = 8                      # user folders kept


def _norm_dir(path, mod=os.path):
    """A folder's spelling for the key (Windows: case and slashes do not matter)."""
    return mod.normcase(mod.normpath(mod.abspath(path) if mod is os.path else path))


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
    """What the set-aside is once per: the text of the patched sky shaders and the game's build (the user folder is
    the marker entry's profile, from the folder resolved once: no second spelling of it in the key, Codex r249b)."""
    h = hashlib.sha256(b"skypatch cache reset 3\0")
    h.update(game_build(game_dir).encode("utf-8") + b"\0")
    for rel in (SHADER, MAIN, SKY):
        try:
            got = _read_regular(os.path.join(game_dir, *rel.split("/")), READ_MAX)
            if got:
                h.update(got[0])
        except (OSError, TypeError):
            pass
        h.update(b"\0")
    return h.hexdigest()[:32]


def _profile(root):
    """The user folder's id in the marker: root is the folder resolved once by the caller (os.path.realpath; on
    Windows, case and slashes do not matter)."""
    return hashlib.sha256(_norm_dir(root).encode("utf-8")).hexdigest()[:16]


def _tree_id(root):
    """The identity of the tree at root now (its inode; Windows: its file index through a handle, as _NtDir reads
    it), or None."""
    try:
        if _fd_ok():
            return str(os.stat(root).st_ino)
        api = _win_api()
        h = api.open_root(root)
        try:
            return str(api.info(h)[1][1])
        finally:
            api.close(h)
    except (OSError, TypeError, ValueError, Refused):
        return None


def _marker_entries(backup_dir):
    """[(profile, key, tree)]: the last successful reset per user folder, oldest first, with the identity of the tree
    it was done in (lines of another format ignored)."""
    try:
        got = _read_regular(os.path.join(backup_dir, RESET_MARKER), 64 << 10)
        lines = got[0].decode("utf-8").splitlines() if got else []
    except (OSError, TypeError, UnicodeDecodeError):
        return []
    out = []
    for line in lines:
        f = line.split()
        if len(f) == 3:
            out.append((f[0], f[1], f[2]))
    return out


def _marker_done(backup_dir, root, key):
    """The last reset of this user folder was for key, in the tree at root now (another build or text since in this
    folder, or another tree put at its path - a restored backup: not done)."""
    got = {p: (k, t) for p, k, t in _marker_entries(backup_dir)}.get(_profile(root))
    return got is not None and got == (key, _tree_id(root))


def _write_marker(backup_dir, root, key, tree):
    """The reset of the tree `tree` (the identity the set-aside opened, refresh_cache) at root recorded for key."""
    if not tree:
        return False
    prof = _profile(root)
    entries = [e for e in _marker_entries(backup_dir) if e[0] != prof][-(RESET_KEEP - 1):] + [(prof, key, tree)]
    try:
        os.makedirs(backup_dir, exist_ok=True)
        _write(os.path.join(backup_dir, RESET_MARKER), "".join(f"{p} {k} {t}\n" for p, k, t in entries))
    except OSError:
        return False
    return True


def _clear_marker(backup_dir):
    """The marker removed: True when it is gone (or there is no backup_dir to hold one), False when it is still there
    (it could not be removed)."""
    if not backup_dir:
        return True
    try:
        os.remove(os.path.join(backup_dir, RESET_MARKER))
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def _game_write(backup_dir, path, text):
    """A game shader file written, the marker cleared first (Codex r249b): every user folder's caches may hold builds
    of the text being replaced, and a patch stopping partway must not leave a marker certifying them. A marker that
    cannot be removed: the file is not written (OSError), so the old text and the old marker stay together."""
    if not _clear_marker(backup_dir):
        raise PermissionError(errno.EACCES, "the shader-cache marker could not be cleared", path)
    _write(path, text)


def _forget_other(game_dir, user_dir, backup_dir):
    """This user folder's marker entry dropped when it is for another key: another build or shader text started
    from this launcher with this folder (patched, current, skipped or failed, its reset done or not) leaves its own
    builds in the caches, so going back to the build of the entry is a new reset (Codex r249b)."""
    if not user_dir or not backup_dir:
        return
    root = os.path.realpath(user_dir)
    prof, entries = _profile(root), _marker_entries(backup_dir)
    if not any(p == prof for p, _, _ in entries):
        return
    key = cache_key(game_dir)
    if all(k == key for p, k, _ in entries if p == prof):
        return
    rest = [e for e in entries if e[0] != prof]
    try:
        if rest:
            _write(os.path.join(backup_dir, RESET_MARKER), "".join(f"{p} {k} {t}\n" for p, k, t in rest))
        else:
            _clear_marker(backup_dir)
    except OSError:
        _clear_marker(backup_dir)


# Never outside temp/shaders (Codex r249a, r249b): the folder is reached from the user folder (resolved once) one
# level at a time, a link or junction at temp, at shaders or at a cache file refused and reported (never followed,
# never moved), and only the known names in CACHE_FILES renamed. No path string is resolved twice for an operation:
# POSIX: the folder's descriptor opened with O_NOFOLLOW, the listing and every rename relative to it (a link swapped
# in later changes nothing). Windows (no dir_fd): the same through handles (_WinApi): each level opened with
# NtCreateFile relative to the handle above it (FILE_OPEN_REPARSE_POINT: a junction is opened itself and refused),
# held without delete sharing, listed through its handle, and each cache file opened relative to the shaders handle
# and renamed through its own handle (FileRenameInformation, RootDirectory = the shaders handle): a junction put on
# a held folder later (FILE_WRITE_ATTRIBUTES is outside the share check) is never resolved. Elsewhere without dir_fd:
# refused. After the renames the tree is walked again from the resolved user folder and compared level by level.
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class Refused(Exception):
    """A link or junction where the cache folder should be, or a folder that changed under us: left alone."""


def _is_link(st):
    """An lstat result that is a symlink, or (Windows) any reparse point: a junction, a mount point, a symlink."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _fd_ok():
    """The descriptor-relative calls are there (Linux, macOS; not Windows). (os.replace shares os.rename's code and
    its src_dir_fd / dst_dir_fd, but only os.rename is listed in supports_dir_fd.)"""
    return (os.rename in os.supports_dir_fd and os.stat in os.supports_dir_fd and os.listdir in os.supports_fd
            and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"))


def _absent_or_raise(e, lst):
    """A folder level that could not be opened: None when it is not there or not a folder (no caches: confirmed),
    Refused for a link, else the error itself."""
    if e.errno == errno.ENOENT:
        return None
    try:
        st = lst()
    except FileNotFoundError:
        return None
    if _is_link(st):
        raise Refused("a link or junction: left alone")
    if not stat.S_ISDIR(st.st_mode):
        return None
    raise e


def _ident(st):
    return (st.st_dev, st.st_ino)


class _Dir:
    """The user folder (opened from the path resolved once) and, when present, its temp/shaders: ids holds each
    level's identity, root first (the marker's tree: Codex r249b P1 #2)."""

    def __init__(self):
        self.ids, self.present = [], False

    def verify(self, root):
        """The known cache files in temp/shaders now, walked again from root: Refused when the user folder or a
        level that was opened is another tree now (moved aside and replaced, a link put in), so a set-aside done in
        one tree never certifies another."""
        fresh = type(self)()
        try:
            fresh.open(root)
            n = min(len(fresh.ids), len(self.ids))
            if fresh.ids[:n] != self.ids[:n] or (self.present and not fresh.present):
                raise Refused("changed while its caches were set aside: left alone")
            return [x for x in fresh.listdir() if _known(x)] if fresh.present else []
        finally:
            fresh.close()


class _FdDir(_Dir):
    def __init__(self):
        super().__init__()
        self.fds = []

    def open(self, root):
        flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(root, flags)                                   # (the configured folder, resolved once)
        self.fds.append(fd)
        self.ids.append(_ident(os.fstat(fd)))
        for part in CACHE_DIR.split("/"):
            try:
                fd = os.open(part, flags | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as e:
                if _absent_or_raise(e, lambda: os.stat(part, dir_fd=fd, follow_symlinks=False)) is None:
                    return self
            self.fds.append(fd)
            self.ids.append(_ident(os.fstat(fd)))
        self.present = True
        return self

    def listdir(self):
        return os.listdir(self.fds[-1]) if self.present else []

    def lstat(self, name):
        return os.stat(name, dir_fd=self.fds[-1], follow_symlinks=False)

    def replace(self, a, b):
        os.replace(a, b, src_dir_fd=self.fds[-1], dst_dir_fd=self.fds[-1])

    def close(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds = []


# NTSTATUS values _WinApi turns into Python's errors
_NT_ERRORS = {0xC0000034: (FileNotFoundError, errno.ENOENT, "not found"),
              0xC000003A: (FileNotFoundError, errno.ENOENT, "not found"),
              0xC0000103: (NotADirectoryError, errno.ENOTDIR, "not a folder"),
              0xC00000BA: (IsADirectoryError, errno.EISDIR, "a folder"),
              0xC0000043: (PermissionError, errno.EACCES, "in use (the game running?)"),
              0xC0000022: (PermissionError, errno.EACCES, "access denied"),
              0xC0000035: (FileExistsError, errno.EEXIST, "exists")}


def _nt_error(status, name):
    status &= 0xFFFFFFFF
    cls, num, text = _NT_ERRORS.get(status, (OSError, errno.EIO, f"NTSTATUS 0x{status:08X}"))
    return cls(num, text, name)


def _rename_info(dir_handle, new_name):
    """FILE_RENAME_INFORMATION for NtSetInformationFile: ReplaceIfExists TRUE, RootDirectory = dir_handle (the target
    name relative to it), the name in UTF-16 (layout: BOOLEAN padded to a pointer, HANDLE, ULONG length, WCHARs)."""
    import ctypes
    import struct
    ptr = ctypes.sizeof(ctypes.c_void_p)
    name = new_name.encode("utf-16-le")
    buf = ctypes.create_string_buffer(2 * ptr + 4 + len(name) + 2)
    struct.pack_into("B", buf, 0, 1)
    struct.pack_into("Q" if ptr == 8 else "I", buf, ptr, dir_handle or 0)
    struct.pack_into("I", buf, 2 * ptr, len(name))
    buf[2 * ptr + 4:2 * ptr + 4 + len(name)] = name
    return buf


def _parse_full_dir_info(raw):
    """[(name, attributes)] from a FILE_FULL_DIR_INFO buffer (GetFileInformationByHandleEx): NextEntryOffset @0,
    FileAttributes @56, FileNameLength (bytes) @60, FileName @68."""
    import struct
    out, off = [], 0
    while off + 68 <= len(raw):
        nxt, = struct.unpack_from("I", raw, off)
        attrs, nlen = struct.unpack_from("II", raw, off + 56)
        name = bytes(raw[off + 68:off + 68 + nlen]).decode("utf-16-le", "replace")
        if name not in (".", ".."):
            out.append((name, attrs))
        if not nxt:
            break
        off += nxt
    return out


class _WinApi:
    """The Win32 / NT calls _NtDir needs (ctypes, Windows only; a handle is an int). Only mock-tested off Windows
    (the tests play these calls on POSIX descriptors)."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.c, self.w = ctypes, w
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.nt = ctypes.WinDLL("ntdll")
        self.k32.CreateFileW.restype = w.HANDLE
        self.k32.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
        self.k32.CloseHandle.argtypes = (w.HANDLE,)
        self.k32.GetFileInformationByHandle.argtypes = (w.HANDLE, w.LPVOID)
        self.k32.GetFileInformationByHandleEx.argtypes = (w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
        self.nt.NtCreateFile.restype = ctypes.c_long
        self.nt.NtCreateFile.argtypes = (ctypes.POINTER(w.HANDLE), w.DWORD, w.LPVOID, w.LPVOID, w.LPVOID, w.ULONG,
                                         w.ULONG, w.ULONG, w.ULONG, w.LPVOID, w.ULONG)
        self.nt.NtSetInformationFile.restype = ctypes.c_long
        self.nt.NtSetInformationFile.argtypes = (w.HANDLE, w.LPVOID, w.LPVOID, w.ULONG, ctypes.c_int)

        class UnicodeString(ctypes.Structure):
            _fields_ = [("Length", w.USHORT), ("MaximumLength", w.USHORT), ("Buffer", w.LPWSTR)]

        class ObjectAttributes(ctypes.Structure):
            _fields_ = [("Length", w.ULONG), ("RootDirectory", w.HANDLE), ("ObjectName", ctypes.POINTER(UnicodeString)),
                        ("Attributes", w.ULONG), ("SecurityDescriptor", w.LPVOID), ("SecurityQos", w.LPVOID)]

        class IoStatus(ctypes.Structure):
            _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]

        class ByHandleInfo(ctypes.Structure):
            _fields_ = [("attrs", w.DWORD), ("t", w.DWORD * 6), ("volume", w.DWORD), ("size_hi", w.DWORD),
                        ("size_lo", w.DWORD), ("links", w.DWORD), ("index_hi", w.DWORD), ("index_lo", w.DWORD)]

        self.UnicodeString, self.ObjectAttributes, self.IoStatus, self.ByHandleInfo = \
            UnicodeString, ObjectAttributes, IoStatus, ByHandleInfo

    def open_root(self, path):
        """The user folder (resolved once): FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE, shared for
        reading and writing only, FILE_FLAG_BACKUP_SEMANTICS (a folder)."""
        h = self.k32.CreateFileW(path, 0x00100081, 0x1 | 0x2, None, 3, 0x02000000, None)
        if h is None or h == self.w.HANDLE(-1).value:
            err = self.c.get_last_error()
            if err in (2, 3):
                raise FileNotFoundError(errno.ENOENT, "not found", path)
            raise self.c.WinError(err)
        return h

    def open_at(self, dir_h, name, directory=None, delete=False):
        """name in the folder dir_h (one component, no path resolved again): NtCreateFile with RootDirectory = dir_h,
        OBJ_CASE_INSENSITIVE (Windows' own lookup), FILE_OPEN, FILE_OPEN_REPARSE_POINT (a junction or link opened
        itself, never followed), synchronous. directory True: a folder held (FILE_LIST_DIRECTORY, no delete
        sharing); False: a file (DELETE when delete, shared with the game); None: either (attributes only)."""
        c = self.c
        if directory:
            access, share, opts = 0x00100081, 0x1 | 0x2, 0x1
        else:
            access, share, opts = 0x00100080 | (0x10000 if delete else 0), 0x1 | 0x2 | 0x4, \
                0x40 if directory is False else 0
        opts |= 0x20 | 0x00200000                   # FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT
        buf = c.create_unicode_buffer(name)
        us = self.UnicodeString(len(name) * 2, len(name) * 2 + 2, c.cast(buf, self.w.LPWSTR))
        oa = self.ObjectAttributes(c.sizeof(self.ObjectAttributes), dir_h, c.pointer(us), 0x40, None, None)
        io = self.IoStatus()
        h = self.w.HANDLE()
        st = self.nt.NtCreateFile(c.byref(h), access, c.byref(oa), c.byref(io), None, 0, share, 1, opts, None, 0)
        if st < 0:
            raise _nt_error(st, name)
        return h.value

    def info(self, h):
        """(attributes, (volume serial, file index))."""
        bi = self.ByHandleInfo()
        if not self.k32.GetFileInformationByHandle(h, self.c.byref(bi)):
            raise self.c.WinError(self.c.get_last_error())
        return bi.attrs, (bi.volume, (bi.index_hi << 32) | bi.index_lo)

    def listdir(self, h):
        """[(name, attributes)] through the folder's handle (FileFullDirectoryRestartInfo, then FileFullDirectoryInfo
        until ERROR_NO_MORE_FILES)."""
        out, cls = [], 15
        buf = self.c.create_string_buffer(64 << 10)
        while True:
            if not self.k32.GetFileInformationByHandleEx(h, cls, buf, len(buf)):
                err = self.c.get_last_error()
                if err == 18:
                    return out
                raise self.c.WinError(err)
            out += _parse_full_dir_info(buf.raw)
            cls = 14

    def rename_at(self, h, dir_h, new_name):
        """The file open as h renamed to new_name in the folder dir_h, replacing a file there (NtSetInformationFile,
        FileRenameInformation)."""
        info = _rename_info(dir_h, new_name)
        io = self.IoStatus()
        st = self.nt.NtSetInformationFile(h, self.c.byref(io), info, len(info), 10)
        if st < 0:
            raise _nt_error(st, new_name)

    def close(self, h):
        self.k32.CloseHandle(h)


def _win_api():
    """The handle calls for the Windows mode; elsewhere without dir_fd there is no safe rename: refused."""
    if os.name != "nt":
        raise Refused("no descriptor- or handle-relative renames here: left alone")
    return _WinApi()


class _St:
    """An lstat-like result from a handle's attributes (_check reads st_mode and st_file_attributes)."""

    def __init__(self, attrs):
        self.st_file_attributes = attrs
        self.st_mode = stat.S_IFDIR if attrs & 0x10 else stat.S_IFREG


class _NtDir(_Dir):
    """Windows: the user folder and temp/shaders held through handles, every name opened relative to the handle
    above it and renamed through handles (see above)."""

    def __init__(self):
        super().__init__()
        self.api, self.handles = _win_api(), []

    def open(self, root):
        h = self.api.open_root(root)                                # (the configured folder, resolved once)
        self.handles.append(h)
        attrs, fid = self.api.info(h)
        if not attrs & 0x10:
            raise NotADirectoryError(errno.ENOTDIR, "not a folder", root)
        self.ids.append(fid)
        for part in CACHE_DIR.split("/"):
            try:
                h = self.api.open_at(self.handles[-1], part, directory=True)
            except FileNotFoundError:
                return self                                         # (not there: no caches)
            except NotADirectoryError:          # (a file, or a link to one: a link refused, a file is no caches)
                h = self.api.open_at(self.handles[-1], part)
                try:
                    if self.api.info(h)[0] & _REPARSE_POINT:
                        raise Refused("a link or junction: left alone")
                finally:
                    self.api.close(h)
                return self
            self.handles.append(h)
            attrs, fid = self.api.info(h)
            if attrs & _REPARSE_POINT:
                raise Refused("a link or junction: left alone")
            self.ids.append(fid)
        self.present = True
        return self

    def listdir(self):
        return [n for n, _ in self.api.listdir(self.handles[-1])] if self.present else []

    def lstat(self, name):
        h = self.api.open_at(self.handles[-1], name)
        try:
            return _St(self.api.info(h)[0])
        finally:
            self.api.close(h)

    def replace(self, a, b):
        h = self.api.open_at(self.handles[-1], a, directory=False, delete=True)
        try:
            if self.api.info(h)[0] & (_REPARSE_POINT | 0x10):
                raise OSError(errno.ELOOP, "a link or junction: left alone", a)
            self.api.rename_at(h, self.handles[-1], b)
        finally:
            self.api.close(h)

    def close(self):
        for h in reversed(self.handles):
            self.api.close(h)
        self.handles = []


def _open_cache_dir(root):
    """The user folder at root (resolved once by the caller) and its temp/shaders, opened safely (see above): a
    _FdDir / _NtDir (present False when temp/shaders is not there)."""
    d = _FdDir() if _fd_ok() else _NtDir()
    try:
        d.open(root)
    except BaseException:
        d.close()
        raise
    return d


def _err(e):
    return e.strerror or type(e).__name__


def _check(d, name):
    """None when name and its set-aside slot are plain files (or the slot is free), 'gone' when name vanished, else
    why it is left alone."""
    try:
        st = d.lstat(name)
    except FileNotFoundError:
        return "gone"
    except OSError as e:                # (not "no file": reported, the reset left pending)
        return _err(e)
    if _is_link(st):
        return "a link or junction: left alone"
    if not stat.S_ISREG(st.st_mode):
        return "not a plain file: left alone"
    try:
        st = d.lstat(name + OLD_SUFFIX)
    except FileNotFoundError:
        return None
    except OSError as e:
        return _err(e)
    if _is_link(st) or not stat.S_ISREG(st.st_mode):
        return f"its {OLD_SUFFIX} is not a plain file: left alone"
    return None


def cache_files(user_dir):
    """The known cache files the game has in temp/shaders now (names, sorted; links and other entries left out)."""
    try:
        d = _open_cache_dir(os.path.realpath(user_dir))
    except (OSError, Refused):
        return []
    try:
        return sorted(n for n in d.listdir() if _known(n) and _check(d, n) is None)
    except (OSError, Refused):
        return []
    finally:
        d.close()


RUNNING = "the game started: tried again at the next start with it closed"
WRITTEN = "written again meanwhile (the game ran?): tried again at the next start"


def refresh_cache(user_dir, running=None):
    """The game's compiled shaders set aside (renamed *.bnge-old, the previous such copy replaced), so it builds them
    again from the patched files; the game's next start takes longer once. (moved, failed): names, and (name, error)
    for each that could not be moved (Windows: open in a running game; a link) or ('temp/shaders', error) when the
    folder could not be opened or listed - never swallowed: only a folder confirmed absent is "nothing to move".
    Never outside temp/shaders (see above). running (a callable; True, or None for unknown, is "running") is asked
    after the folder's listing and checks and again right before each rename (Codex r249b): a game seen stops the
    renames, the rest reported as (name, RUNNING); after the last rename it is asked once more and the folder listed
    again: a known cache file there (a game that started, wrote it and exited between two answers) is reported."""
    if not user_dir:
        return [], []
    return _refresh(os.path.realpath(user_dir), running)[:2]


def _refresh(root, running):
    """refresh_cache for the user folder resolved once (root): (moved, failed, tree), tree the identity of the user
    folder the set-aside opened, walked and verified (the marker's), None when it could not be opened."""
    moved, failed = [], []
    try:
        d = _open_cache_dir(root)
    except Refused as e:
        return moved, [(CACHE_DIR, str(e))], None
    except OSError as e:                # (not readable: not "no caches"; only a folder confirmed absent is)
        return moved, [(CACHE_DIR, _err(e))], None
    tree = str(d.ids[0][1])

    def alive():
        return running is not None and running() is not False

    try:
        # the snapshot: listed and checked before the game is asked about (a game started during the scan is seen)
        snap = [(n, _check(d, n)) for n in sorted(n for n in d.listdir() if _known(n))]
        todo = []
        for name, why in snap:
            if why == "gone":
                continue
            if why:
                failed.append((name, why))
            else:
                todo.append(name)
        for k, name in enumerate(todo):
            if alive():                 # (right before each rename: a game started meanwhile keeps the rest)
                failed += [(n, RUNNING) for n in todo[k:]]
                return moved, failed, tree
            why = _check(d, name)
            if why == "gone":
                continue
            if why:
                failed.append((name, why))
                continue
            try:
                d.replace(name, name + OLD_SUFFIX)
                moved.append(name)
            except OSError as e:
                failed.append((name, _err(e)))
        if alive():
            failed.append((CACHE_DIR, RUNNING))
            return moved, failed, tree
        # after the last answer: walked again from root and listed (a cache written back between two closed
        # answers is not certified, nor a tree other than the one set aside: Codex r249b)
        for name in sorted(d.verify(root)):
            if name not in [n for n, _ in failed]:
                failed.append((name, WRITTEN))
    except Refused as e:
        failed.append((CACHE_DIR, str(e)))
    except OSError as e:                # (the listing failed: reported, never taken as an empty folder)
        failed.append((CACHE_DIR, _err(e)))
    finally:
        d.close()
    return moved, failed, tree


def _running(game_running, still_running):
    """The game counts as running when the caller said so, or when still_running() (asked now) says True or cannot
    tell (None: a failed process query is not "closed")."""
    return bool(game_running) or (still_running is not None and still_running() is not False)


def reset_cache(game_dir, user_dir, backup_dir, game_running=False, still_running=None):
    """The caches of every graphics API set aside once per patched sky (cache_key), only while the game is not
    running; the marker written only when every cache file there was moved and none came back, so a failure is tried
    again at the next start. The game (the caller's game_running, from before its prompts and the mod install, or
    still_running: a callable, True / False / None for unknown) is asked only after the folder's listing, again
    right before each rename and once more before the folder is listed a last time (refresh_cache): a game started
    meanwhile may still write its old cache back, so the set-aside is done again at the next start (a game started
    after that reads the patched shaders with no cache). {'state': 'done' | 'reset' | 'failed' | 'running' | 'none',
    'moved': [...], 'failed': [(name, error)]}."""
    out = {"state": "none", "moved": [], "failed": []}
    if not user_dir or not backup_dir:
        return out
    root = os.path.realpath(user_dir)       # (resolved once: the key, the scan, the renames and the marker)
    key = cache_key(game_dir)
    if _marker_done(backup_dir, root, key):
        out["state"] = "done"
        return out
    moved, failed, tree = _refresh(root, lambda: _running(game_running, still_running))
    out["moved"] = moved
    out["failed"] = [f for f in failed if f[1] != RUNNING]
    if out["failed"]:
        out["state"] = "failed"
    elif failed:
        out["state"] = "running"
    elif not _write_marker(backup_dir, root, key, tree):
        out["state"] = "failed"
    else:
        out["state"] = "reset"
    return out


def cache_line(cache):
    """The launcher's line for a reset (names only), or '' when there is nothing to say."""
    st = (cache or {}).get("state")
    moved = ", ".join(cache.get("moved") or []) if cache else ""
    if st == "reset":
        return (f"old shader caches set aside: {moved}" if moved else "no old shader caches to set aside") + \
            " (the game builds its shaders again once: the first start may take a minute longer)"
    if st == "failed":
        bad = ", ".join(f"{n} ({e})" for n, e in cache.get("failed") or []) or "the marker file"
        return (f"could not set aside {bad}" + (f" (set aside: {moved})" if moved else "") +
                "; tried again at the next start (close BeamNG.drive first)")
    if st == "running":
        return "old shader caches set aside at the next start with the game closed"
    return ""


def apply(game_dir, mod_dir, backup_dir, user_dir=None, game_running=False, cache=None, still_running=None):
    """Patch the game's shader in place (its original kept in backup_dir) and set our mod's flag: 'patched',
    'current' (patched already), 'skipped' (no game folder or file, or code we do not know: the flag removed) or
    'failed' (the game's folder not writable, a shader write failed: no cache reset then). With the shader
    patched, the game's shader caches are set aside once (reset_cache; not while game_running or still_running()
    says so; the marker cleared first when a shader file was written this start); its outcome goes into the dict
    cache. (The shader files are written while a game runs too: each a whole-file os.replace, so the game reads
    the old text or the new; the caches wait for a start with the game closed.)"""
    _forget_other(game_dir, user_dir, backup_dir)
    state = _apply(game_dir, mod_dir, backup_dir)
    if state == "patched":
        # a shader file written this start: it was stock (a game update, Steam's repair, a restore), so every user
        # folder's caches may hold builds of that stock text since its last reset, even under a key seen before
        _clear_marker(backup_dir)
    if state in ("patched", "current"):
        out = reset_cache(game_dir, user_dir, backup_dir, game_running, still_running)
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
    src = os.path.join(game_dir, *SHADER.split("/")) if game_dir else None
    try:
        text = _read_text(src)
    except (OSError, TypeError, UnicodeDecodeError):
        _flag(mod_dir, False)
        return "skipped"
    if unpatched(text) is not None:
        main = _mark_main(game_dir, True, backup_dir)
        if main == "failed":
            return "failed"
        sky = _sky_file(game_dir, backup_dir, True, backup_dir)
        _flag(mod_dir, True)                                        # (the camera volume is patched either way)
        if sky == "failed":                     # (reported, no cache reset certifying it: tried again next start)
            return "failed"
        # any shader file written this start (the compute shader's marker line too: Codex r249b) is a new reset
        return "patched" if "patched" in (sky, main) else "current"
    new = patched(text)
    if new is None:
        _flag(mod_dir, False)
        return "skipped"
    try:
        os.makedirs(backup_dir, exist_ok=True)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        _write(os.path.join(backup_dir, f"RenderSkyRayMarching.{digest}.hlsl"), text)
        _game_write(backup_dir, src, new)
    except OSError:
        _flag(mod_dir, False)
        return "failed"
    if _mark_main(game_dir, True, backup_dir) == "failed":
        return "failed"
    sky = _sky_file(game_dir, backup_dir, True, backup_dir)
    _flag(mod_dir, True)
    return "failed" if sky == "failed" else "patched"


def _mark_main(game_dir, on, marker_dir=None):
    """The marker line on (first line) / off in the game's compute shader: 'patched' (written), 'done' (as it should
    be already) or 'failed'."""
    path = os.path.join(game_dir, *MAIN.split("/"))
    try:
        text = _read_text(path)
        has = text.startswith(MAIN_MARK)
        if on and not has:
            _game_write(marker_dir, path, MAIN_MARK + text)
        elif not on and has:
            _game_write(marker_dir, path, text[len(MAIN_MARK):])
        else:
            return "done"
    except (OSError, UnicodeDecodeError):
        return "failed"
    return "patched"


def restore(game_dir, mod_dir=None, user_dir=None, backup_dir=None, game_running=False, still_running=None):
    """The game's original shader back (the two lines undone) and our flag removed: 'restored', 'original' (not
    patched) or 'failed'. The caches built from the patched shaders set aside (not while game_running) and the
    once-per-patch marker reset, so a later patch sets them aside again."""
    if mod_dir:
        _flag(mod_dir, False)
    _clear_marker(backup_dir)       # (whatever the outcome; without backup_dir the next patch's write clears it)
    sky = "done"
    if game_dir:
        _mark_main(game_dir, False, backup_dir)
        sky = _sky_file(game_dir, None, False, backup_dir)
    src = os.path.join(game_dir, *SHADER.split("/")) if game_dir else None
    try:
        text = _read_text(src)
        old = unpatched(text)
        if old is None:
            if sky == "patched":
                _undone(user_dir, backup_dir, game_running, still_running)
                return "restored"
            return "original"
        _game_write(backup_dir, src, old)
    except (OSError, TypeError, UnicodeDecodeError):
        return "failed"
    _undone(user_dir, backup_dir, game_running, still_running)
    return "restored"


def _undone(user_dir, backup_dir, game_running, still_running=None):
    _clear_marker(backup_dir)
    refresh_cache(user_dir, running=lambda: _running(game_running, still_running))
