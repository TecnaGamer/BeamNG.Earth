"""Prepare verified Commons sign models in a separate unpacked mod before the game starts."""
import hashlib
import html
import json
import os
from pathlib import Path
import re
import tempfile
import time
import netfetch
from urllib.parse import urlencode

import plmapillary

VFS = "levels/beamng_earth/art/shapes/beamngEarth/pl_signs_extra"
LICENSES = {"Public domain", "CC0", "CC BY 3.0", "CC BY 4.0", "CC BY-SA 2.5", "CC BY-SA 3.0", "CC BY-SA 4.0"}
MAX_REGISTRY_BYTES = 2 << 20
MAX_SOURCE_BYTES = 6 << 20


def folder(user_dir):
    return Path(user_dir) / "mods/unpacked/beamng_earth_pl_signs" / VFS


def download(url):
    return netfetch.default_fetcher().get(url, max_bytes=MAX_SOURCE_BYTES).body


def provenance(code, entry):
    if entry.get("license") in LICENSES:
        return entry
    args = dict(action="query", format="json", titles="File:PL road sign " + code + ".svg", prop="imageinfo",
                iiprop="sha1|extmetadata", iiextmetadatafilter="Artist|LicenseShortName")
    page = next(iter(json.loads(download("https://commons.wikimedia.org/w/api.php?" + urlencode(args)))["query"]["pages"].values()))
    info = page["imageinfo"][0]
    if info["sha1"] != entry["sha1"]:
        raise ValueError("Original changed")
    meta = info["extmetadata"]
    license_name = meta["LicenseShortName"]["value"]
    if license_name not in LICENSES:
        raise ValueError("Unverified licence")
    return dict(entry, license=license_name, credit=html.unescape(re.sub("<[^>]+>", "", meta.get("Artist", {}).get("value", ""))))


def prepare(user_dir, originals=None):
    from xproc import _try_lock
    root = folder(user_dir)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "prepare.lock").open("a+b") as guard:
        if not _try_lock(guard.fileno()):
            print("Przygotowanie modeli jest juz uruchomione.")
            return
        _prepare(root, originals)


def _group(code):
    return "pl_" + code.lower().replace("-", "_").replace(".", "_")


def _migrate_face(root, name):
    """Upgrade an old prepared face only when the player runs the preparer."""
    from build_pl_signs import write_face_dds
    from PIL import Image
    png = root / (name + "_face_256.png")
    if not png.is_file():
        return
    try:
        with tempfile.TemporaryDirectory(dir=root) as tmp, Image.open(png) as image:
            if image.size != (256, 256):
                return
            staged = Path(tmp) / (name + "_face_256.dds")
            write_face_dds(staged, image.convert("RGBA"))
            os.replace(staged, root / staged.name)
    except (OSError, ValueError, Image.DecompressionBombError):
        # A damaged legacy image can be rebuilt from the original below.
        return


def prepared(root, inventory, bundled, *, migrate=False):
    """Use the same installed model checks at server startup and when resuming."""
    try:
        with (root / "ready.json").open("rb") as file:
            data = file.read(MAX_REGISTRY_BYTES + 1)
        if len(data) > MAX_REGISTRY_BYTES:
            return {}
        records = json.loads(data)
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    if not isinstance(records, dict):
        return {}
    ready = {}
    for code in sorted(records):
        if code not in inventory or code in bundled:
            continue
        item = records[code]
        name = _group(code)
        if (not isinstance(item, dict) or item.get("sha1") != inventory[code]["sha1"]
                or item.get("group") != name or not (root / (name + "_plate.dae")).is_file()):
            continue
        face = root / (name + "_face_256.dds")
        if migrate and not face.is_file():
            _migrate_face(root, name)
        if face.is_file():
            ready[code] = item
    return ready


def _prepare(root, originals):
    from build_pl_signs import PLATE_REVISION, make_model, material
    inventory = json.loads((plmapillary.DATA / "commons.json").read_bytes())
    bundled = set(json.loads((plmapillary.DATA / "catalog.json").read_bytes())) & inventory.keys()
    ready = prepared(root, inventory, bundled, migrate=True)
    outdated = {code for code, item in ready.items() if item.get("plate_revision") != PLATE_REVISION}

    def save():
        mats = {v["group"]: material(v["group"], VFS) for v in ready.values()}
        plmapillary.atomic_write(root / "extra.materials.json", json.dumps(mats, sort_keys=True).encode())
        plmapillary.atomic_write(root / "ready.json", json.dumps(ready, sort_keys=True).encode())

    def report():
        missing = sorted(inventory.keys() - bundled - ready.keys())
        print(f"Gotowe modele: {len(inventory) - len(missing)}/{len(inventory)} | W paczce: {len(bundled)}"
              f" | Dodatkowe: {len(ready)} | Brakuje: {len(missing)}")
        if missing:
            print("Brakujace warianty:", ", ".join(missing))
        if outdated:
            print("Pozostaly starsze wymiary tarcz:", ", ".join(sorted(outdated)))

    save()  # Drop stale materials and refresh previous builds even during a download pause.
    if not outdated and len(ready) + len(bundled) == len(inventory):
        return report()
    wanted = set(plmapillary.classes().values())
    wanted.update(code for code in inventory if code.startswith("B-33-"))
    sample = {r[3] for r in json.loads((plmapillary.DATA / "mapillary.json").read_bytes())}
    ordered = sorted(inventory, key=lambda code: (code not in sample, code not in wanted, code))
    pause = root / "retry-after.txt"
    paused = False
    if pause.is_file():
        try:
            paused = float(pause.read_text()) > time.time()
        except ValueError:
            pass
    if paused:
        print("Wikimedia poprosila o przerwe.")
        if not originals:
            return report()
    for code in ordered:
        if code in bundled or (code in ready and code not in outdated) or not re.fullmatch(r"[A-Z]-[A-Za-z0-9.-]+", code):
            continue
        # A local SVG can still require a Commons request to confirm its licence.
        if paused and inventory[code].get("license") not in LICENSES:
            continue
        name = _group(code)
        try:
            local = root / (code + ".svg") if code in outdated else None
            if local and not local.is_file():
                local = None
            if originals:
                local = next((originals / n for n in (code + ".svg", "PL_road_sign_" + code + ".svg",
                            "PL road sign " + code + ".svg") if (originals / n).is_file()), local)
                if local is None:
                    continue
            entry = provenance(code, inventory[code])
            if local:
                with local.open("rb") as file:
                    data = file.read(MAX_SOURCE_BYTES + 1)
                if len(data) > MAX_SOURCE_BYTES:
                    raise ValueError("Original exceeds size limit")
            else:
                data = download(entry["url"])
            if hashlib.sha1(data).hexdigest() != entry["sha1"]:
                raise ValueError("Wikimedia checksum mismatch")
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                stage = Path(tmp)
                (stage / (code + ".svg")).write_bytes(data)
                make_model(code, {"sha256": hashlib.sha256(data).hexdigest()}, art=stage, out=stage)
                if not all((stage / (name + suffix)).is_file() for suffix in ("_plate.dae", "_face_256.dds")):
                    raise ValueError("Missing sign mesh or texture")
                for f in sorted(stage.iterdir()):
                    os.replace(f, root / f.name)
            credit = dict(entry, group=name, plate_revision=PLATE_REVISION)
            if not credit.get("license_url"):
                license_name = credit["license"]
                if license_name.startswith("CC BY"):
                    family, version = license_name.removeprefix("CC ").lower().split()
                    credit["license_url"] = f"https://creativecommons.org/licenses/{family}/{version}/"
                elif license_name == "CC0":
                    credit["license_url"] = "https://creativecommons.org/publicdomain/zero/1.0/"
            ready[code] = credit
            outdated.discard(code)
            save()
            print(f"Gotowy model: {code} [{len(bundled) + len(ready)}/{len(inventory)}]", flush=True)
            if not local:
                time.sleep(1)
        except netfetch.FetchError as exc:
            if exc.status == 429:
                delay = exc.retry_after or 600
                plmapillary.atomic_write(pause, str(time.time() + delay).encode())
                print("Wikimedia ograniczyla pobieranie. Uruchom przygotowanie modeli ponownie pozniej.")
                paused = True
            elif exc.status in (None, 403, 500, 502, 503, 504):
                print("Serwer Wikimedia jest niedostepny (HTTP %s)." % exc.status)
                paused = True
            else:
                print("Pominieto", code, "HTTP", exc.status)
            if paused and not originals:
                break
        except (ValueError, KeyError, IndexError) as exc:
            print("Pominieto", code, str(exc))
    report()
