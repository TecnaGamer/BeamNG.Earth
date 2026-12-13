"""Hot-swappable, data-only storefronts from the player's BeamNG user folder."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import lru_cache, wraps
import hashlib
import inspect
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
import threading
import time
import zipfile
import zlib

_pinned = ContextVar("storefront_pack_pinned", default=False)


active = ContextVar("storefront_pack", default=None)
_lock = threading.RLock()
_seen = {}
_ASSET = re.compile(r"[a-z0-9_-]{1,100}\.(glb|png)")
_MAX_SIZE = 256 << 20
_RESERVED = {"CON", "PRN", "NUL", "AUX"} | {f"{prefix}{i}" for prefix in ("COM", "LPT") for i in range(10)}


def enabled():
    """Are the opt-in storefronts on in this server (BNE_STOREFRONTS, a restart key: experimental.FEATURES)? The one
    reader the callers share, in the shape test_experimental checks against experimental.env_on."""
    return os.environ.get("BNE_STOREFRONTS") == "1"


def archive_path(root):
    root = Path(root)
    if root.name.lower() == "beamngearth" and root.parent.name.lower() == "temp":
        return root.parent.parent / "settings" / "beamngEarth" / "storefront-pack" / "pack.zip"


class Pack:
    def __init__(self, digest, folder, data):
        from storeidentity import Identity, STYLES, normalized_name, source_key

        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("chains", {}), dict):
            raise ValueError("Unsupported storefront pack version")
        self.digest = digest
        self.folder = folder
        self.names = {}
        self.identities = {}
        self.assets = {}
        self.sites = []
        self.replaces = set()
        for source, row in data.get("chains", {}).items():
            if not isinstance(row, dict) or not isinstance(source, str) or not source.strip():
                raise ValueError("Invalid storefront source")
            key = "pack_" + source_key(source)
            label, style = row["label"], row["style"]
            if style not in STYLES or not isinstance(label, str) or not 1 <= len(label) <= 80:
                raise ValueError("Invalid chain label or style")
            colors = row["paint"], row["ink"]
            if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", color) for color in colors):
                raise ValueError("Invalid storefront colors")
            for field, suffix in (("model", ".glb"), ("sign", ".png")):
                if field in row:
                    self.asset(row[field], suffix)
            if "model" in row and not all(math.isfinite(v) and v > 0 for v in (row["width"], row["depth"])):
                raise ValueError("Invalid template footprint")
            aliases = row.get("aliases", [])
            if not isinstance(aliases, list) or not all(isinstance(a, str) and a.strip() for a in aliases):
                raise ValueError("Invalid storefront aliases")
            for alias in [source, *aliases]:
                name = normalized_name(alias)
                if name in self.names and self.names[name] != source:
                    raise ValueError("Ambiguous chain alias")
                self.names[name] = source
            self.identities[source.casefold()] = Identity(key, label, style, *colors)
            self.assets[key] = row
        for index, row in enumerate(data.get("sites", [])):
            if not isinstance(row, dict):
                raise ValueError("Invalid placed model")
            filename = row["file"]
            self.asset(filename, ".glb")
            if not (-90 <= row["lat"] <= 90 and -180 <= row["lon"] <= 180):
                raise ValueError("Invalid site coordinates")
            site = dict(row, file=f"{folder.name}/{filename}", id=f"local_pack_{digest}_{index}")
            self.sites.append(site)
            replacements = row.get("replaces", [])
            if not isinstance(replacements, list) or not all(isinstance(f, str) for f in replacements):
                raise ValueError("Invalid replacement filenames")
            self.replaces.update(replacements)

    def asset(self, name, suffix):
        if not isinstance(name, str) or not _ASSET.fullmatch(name) or not name.endswith(suffix) or not (self.folder / name).is_file():
            raise ValueError(f"Missing or invalid pack asset {name!r}")
        return self.folder / name


# Pack assets are local, but the archive and its extracted files are untrusted.
# Count scene occurrences, not distinct nodes: the decoder visits each instance.
_MAX_GLB_BYTES = 32 << 20
_MAX_JSON_BYTES = 4 << 20
_MAX_NODE_VISITS = 4096
_MAX_DEPTH = 64
_MAX_PRIMITIVES = 2048
_MAX_VERTICES = 200_000
_MAX_TRIANGLES = 200_000
_MAX_TEXTURE_DIMENSION = 4096
_MAX_TEXTURE_PIXELS = 16 << 20
_MAX_SIGN_PIXELS = 4096 * 4096
_PACK_IMPORT_SECONDS = 90


def _index(rows, index):
    if type(index) is not int or not 0 <= index < len(rows):
        raise ValueError("Invalid storefront GLB reference")
    return rows[index]


def _view_range(doc, chunk, index):
    row = _index(doc.get("bufferViews", []), index)
    start, length = row.get("byteOffset", 0), row["byteLength"]
    if (row.get("buffer", 0) != 0 or type(start) is not int or type(length) is not int
            or start < 0 or length < 0 or start + length > len(chunk)):
        raise ValueError("Invalid storefront GLB buffer view")
    return row, start, length


def _accessor_count(doc, chunk, index, expected, types):
    row = _index(doc.get("accessors", []), index)
    view, _, length = _view_range(doc, chunk, row["bufferView"])
    sizes = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
    kind, dtype, count = row["type"], row["componentType"], row["count"]
    if kind != expected or dtype not in types or type(count) is not int or count < 1 or "sparse" in row:
        raise ValueError("Invalid storefront GLB accessor")
    element = sizes[dtype] * {"SCALAR": 1, "VEC2": 2, "VEC3": 3}[kind]
    stride, offset = view.get("byteStride", element), row.get("byteOffset", 0)
    if (type(stride) is not int or type(offset) is not int or offset < 0
            or stride < element or offset + (count - 1) * stride + element > length):
        raise ValueError("Invalid storefront GLB accessor range")
    return count


def _image_pixels(image):
    if (image.format not in ("PNG", "JPEG") or getattr(image, "n_frames", 1) != 1
            or not 1 <= image.width <= _MAX_TEXTURE_DIMENSION
            or not 1 <= image.height <= _MAX_TEXTURE_DIMENSION):
        raise ValueError("Invalid storefront image")
    return image.width * image.height


def _texture_budget(doc, chunk, materials):
    import io
    from PIL import Image
    pixels = 0
    for index in materials:
        material = _index(doc.get("materials", []), index)
        tex = material.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        if tex is None:
            continue
        texture = _index(doc.get("textures", []), tex["index"])
        image = _index(doc.get("images", []), texture["source"])
        if "uri" in image:
            # Pack GLBs must be self-contained without a second text encoding of image data.
            raise ValueError("Storefront GLB textures must be embedded buffer views")
        _, offset, length = _view_range(doc, chunk, image["bufferView"])
        with Image.open(io.BytesIO(memoryview(chunk)[offset:offset + length])) as img:
            pixels += _image_pixels(img)
        if pixels > _MAX_TEXTURE_PIXELS:
            raise ValueError("Storefront GLB exceeds decoded texture budget")


def read_glb(path):
    """Bound the read itself, including if a cached file was independently replaced."""
    with open(path, "rb") as stream:
        blob = stream.read(_MAX_GLB_BYTES + 1)
    if len(blob) > _MAX_GLB_BYTES:
        raise ValueError("Oversized storefront GLB")
    return blob


def validate_glb(blob):
    import threedmr
    from PIL import Image
    try:
        if len(blob) > _MAX_GLB_BYTES or struct.unpack_from("<4sII", blob) != (b"glTF", 2, len(blob)):
            raise ValueError("Invalid storefront GLB header")
        offset, chunks = 12, []
        while offset < len(blob):
            length, kind = struct.unpack_from("<I4s", blob, offset)
            if length % 4 or offset + 8 + length > len(blob) or len(chunks) == 2:
                raise ValueError("Invalid storefront GLB chunk")
            if kind == b"JSON" and length > _MAX_JSON_BYTES:
                raise ValueError("Oversized storefront GLB metadata")
            chunks.append(kind)
            offset += 8 + length
        if chunks != [b"JSON", b"BIN\0"]:
            raise ValueError("Storefront GLB must contain JSON and one embedded buffer")
        doc, chunk = threedmr._parse_glb(blob)
        nodes, meshes = doc.get("nodes", []), doc.get("meshes", [])
        scene = _index(doc["scenes"], doc.get("scene", 0))
        roots = scene["nodes"]
        if not roots or len(roots) > _MAX_NODE_VISITS or len(nodes) > _MAX_NODE_VISITS:
            raise ValueError("Invalid storefront GLB scene size")
        todo = [(root, ()) for root in roots]
        visits = primitives = vertices = triangles = 0
        materials = set()
        while todo:
            index, path = todo.pop()
            visits += 1
            if index in path or len(path) >= _MAX_DEPTH or visits > _MAX_NODE_VISITS:
                raise ValueError("Invalid or oversized storefront GLB scene graph")
            node = _index(nodes, index)
            children = node.get("children", [])
            if not isinstance(children, list) or visits + len(todo) + len(children) > _MAX_NODE_VISITS:
                raise ValueError("Oversized storefront GLB scene graph")
            todo.extend((child, (*path, index)) for child in children)
            for key, size in (("matrix", 16), ("translation", 3), ("rotation", 4), ("scale", 3)):
                if key in node:
                    row = node[key]
                    if len(row) != size or any(type(n) not in (int, float) or not math.isfinite(n) for n in row):
                        raise ValueError("Invalid storefront GLB transform")
            if "mesh" not in node:
                continue
            for prim in _index(meshes, node["mesh"]).get("primitives", []):
                primitives += 1
                if primitives > _MAX_PRIMITIVES:
                    raise ValueError("Storefront GLB exceeds primitive budget")
                if prim.get("mode", 4) != 4 or threedmr._prim_compression(prim):
                    raise ValueError("Storefront GLB must use uncompressed indexed triangles")
                attrs = prim["attributes"]
                floats = (5120, 5121, 5122, 5123, 5126)
                count = _accessor_count(doc, chunk, attrs["POSITION"], "VEC3", floats)
                for attr, expected in (("TEXCOORD_0", "VEC2"), ("NORMAL", "VEC3")):
                    if attr in attrs and _accessor_count(doc, chunk, attrs[attr], expected, floats) != count:
                        raise ValueError("Mismatched storefront GLB attribute count")
                indices = _accessor_count(doc, chunk, prim["indices"], "SCALAR", (5121, 5123, 5125))
                if indices % 3:
                    raise ValueError("Invalid storefront GLB triangle count")
                vertices += count
                triangles += indices // 3
                if vertices > _MAX_VERTICES or triangles > _MAX_TRIANGLES:
                    raise ValueError("Storefront GLB exceeds geometry budget")
                if "material" in prim:
                    materials.add(prim["material"])
        if not triangles:
            raise ValueError("Empty storefront GLB scene")
        _texture_budget(doc, chunk, materials)
    except (IndexError, KeyError, AttributeError, TypeError, struct.error, OverflowError,
            Image.DecompressionBombError, RecursionError) as error:
        raise ValueError("Unreadable storefront GLB") from error


def validate_asset(path):
    if path.suffix == ".png":
        from PIL import Image
        try:
            with Image.open(path) as img:
                if img.format != "PNG" or _image_pixels(img) > _MAX_SIGN_PIXELS:
                    raise ValueError("Invalid storefront sign")
                img.verify()
        except Image.DecompressionBombError as error:
            raise ValueError("Oversized storefront sign") from error
        return
    import threedmr
    blob = read_glb(path)
    validate_glb(blob)
    try:
        if not len(threedmr.gltf_mesh(blob)[2]):
            raise ValueError("Empty GLB mesh")
    except (threedmr.UnsupportedModelError, IndexError, KeyError, AttributeError, struct.error, OverflowError) as error:
        raise ValueError(f"Unreadable model {path.name}") from error


def _validate_import(stage, names, result):
    """Decode staged assets in a fresh, time-limited process; report only status."""
    try:
        for name in names:
            validate_asset(stage / name)
    except Exception as error:
        result.send((False, f"{type(error).__name__}: {error}"[:500]))
    else:
        result.send((True, ""))
    finally:
        result.close()


def _validate_staged(stage, names):
    if not names:
        return
    from multiprocessing import get_context
    ctx = get_context("spawn")
    received, sent = ctx.Pipe(duplex=False)
    worker = ctx.Process(target=_validate_import, args=(stage, names, sent))
    try:
        worker.start()
        sent.close()
        import v2host
        import xproc

        deadline = time.monotonic() + _PACK_IMPORT_SECONDS
        with v2host.blocked():
            while True:
                xproc.check_cancel()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("Storefront pack validation timed out")
                if received.poll(min(.04, remaining)):
                    ok, error = received.recv()
                    break
        if not ok:
            raise ValueError(error)
    finally:
        sent.close()
        received.close()
        if worker.pid is not None:
            worker.join(1)
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()


@contextmanager
def _import_lock(cache, digest, wait=95):
    """One cold extraction/validation per digest. Closing the descriptor also releases the lock on process exit."""
    # Leave the tiny lock file in place: unlinking it while another process waits can split the lock on Unix.
    lock = cache / ("pack_v2_" + digest + ".lock")
    deadline = time.monotonic() + wait
    import v2host
    import xproc

    with lock.open("a+b") as stream:
        with ExitStack() as waiting:
            yielded = False
            while True:
                xproc.check_cancel()
                try:
                    if sys.platform == "win32":
                        import msvcrt
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as error:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Waiting for storefront pack import") from error
                    if not yielded:
                        waiting.enter_context(v2host.blocked())
                        yielded = True
                    time.sleep(.04)
        xproc.check_cancel()
        yield


def _load(path, root):
    import xproc

    xproc.check_cancel()
    with path.open("rb") as stream, zipfile.ZipFile(stream) as archive:
        if os.fstat(stream.fileno()).st_size > _MAX_SIZE:
            raise ValueError("Pack exceeds 256 MiB")
        stream.seek(0)
        hasher = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b""):
            xproc.check_cancel()
            hasher.update(block)
        digest = hasher.hexdigest()
        cache = root / "threedmr_cache"
        dest = cache / ("pack_v2_" + digest)
        files = archive.infolist()
        if (len(files) > 6000 or sum(f.file_size for f in files) > _MAX_SIZE
                or len({f.filename for f in files}) != len(files)
                or any(Path(f.filename).stem.upper() in _RESERVED for f in files)
                or any(f.filename != "pack.json" and not _ASSET.fullmatch(f.filename) for f in files)):
            raise ValueError("Invalid storefront pack contents")
        if archive.getinfo("pack.json").file_size > 4 << 20:
            raise ValueError("Oversized storefront manifest")
        data = json.loads(archive.read("pack.json"))
        if not dest.is_dir():
            cache.mkdir(parents=True, exist_ok=True)
            with _import_lock(cache, digest):
                # A different tile/server process may have atomically published while we waited.
                if not dest.is_dir():
                    with tempfile.TemporaryDirectory(dir=cache) as tmp:
                        stage = Path(tmp) / "assets"
                        stage.mkdir()
                        for f in files:
                            xproc.check_cancel()
                            if f.filename != "pack.json":
                                with archive.open(f) as src, (stage / f.filename).open("wb") as dst:
                                    shutil.copyfileobj(src, dst)
                        _validate_staged(stage, [f.filename for f in files if f.filename != "pack.json"])
                        Pack(digest, stage, data)
                        stage.rename(dest)
    return Pack(digest, dest, data)


def snapshot(root):
    if _pinned.get():
        return active.get()
    if not root or not enabled():
        return None
    root = Path(root)
    path = archive_path(root)
    if path is None:
        return None
    def file_stamp():
        st = path.stat()
        return st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size

    with _lock:
        previous, prior = _seen.get(root, (None, None))
        try:
            stamp = file_stamp()
        except FileNotFoundError:
            _seen.pop(root, None)
            return None
        except OSError:
            return prior
        if previous == stamp:
            return prior

    # Holding the process-wide lock here would park other scheduler threads without
    # yielding their slots. Only the per-digest OS lock covers extraction/validation.
    try:
        pack = _load(path, root)
    except TimeoutError:
        # This is not a malformed pack. Keep the prior revision and retry on the next lookup.
        with _lock:
            return _seen.get(root, (None, None))[1]
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, SyntaxError, OverflowError, EOFError, zlib.error,
            zipfile.BadZipFile) as error:
        logging.getLogger("earthd.storefronts").warning("Could not load %s: %s", path, error)
        with _lock:
            pack = _seen.get(root, (None, None))[1]

    with _lock:
        try:
            if file_stamp() != stamp:
                return _seen.get(root, (None, None))[1]
        except FileNotFoundError:
            _seen.pop(root, None)
            return None
        except OSError:
            return _seen.get(root, (None, None))[1]
        # Another thread may have published the same input while we built/waited.
        concurrent, current = _seen.get(root, (None, None))
        if concurrent == stamp:
            return current
        _seen[root] = stamp, pack
        return pack


def tile_scope(parameter, *, session_dir=False):
    """Pin one revision through a tile's cache lookup, model selection and cache write."""
    def decorate(fn):
        index = list(inspect.signature(fn).parameters).index(parameter)

        @wraps(fn)
        def generate(*args, **kwargs):
            if _pinned.get() or not enabled():
                return fn(*args, **kwargs)
            root = args[index] if len(args) > index else kwargs.get(parameter)
            if root and session_dir:
                root = Path(root).parent
            selection = active.set(snapshot(root))
            pinned = _pinned.set(True)
            try:
                return fn(*args, **kwargs)
            finally:
                _pinned.reset(pinned)
                active.reset(selection)
        return generate
    return decorate


@lru_cache(maxsize=128)
def _sign(path):
    from PIL import Image
    with Image.open(path) as img:
        if img.format != "PNG" or _image_pixels(img) > _MAX_SIGN_PIXELS:
            raise ValueError("Oversized storefront sign")
        img.thumbnail((1200, 128), Image.Resampling.LANCZOS)
        return img.convert("RGB")


def sign(identity, aspect):
    pack = active.get()
    row = pack.assets.get(identity.key) if pack else None
    if row and "sign" in row:
        from PIL import Image, ImageOps
        size = (max(64, min(1200, round(128 * aspect))), 128)
        return ImageOps.pad(_sign(pack.folder / row["sign"]), size, method=Image.Resampling.LANCZOS, color=identity.paint)
