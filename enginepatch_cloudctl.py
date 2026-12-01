"""Windows cloud settings, found by masked signatures and followed by enginepatch.py (data only)."""
import math
import os
import stat
import struct
import sys

import enginepatch as ep

STATUS_FILE = "beamngEarth_cloudctl.txt"
CTL_FILE = "beamngearth_clouds_ctl"
RECORD = struct.Struct("<4sI6f")
OFFSETS = (0x458, 0x464, 0x468, 0x484, 0x488, 0x48c)
BITS = (1, 2, 4, 8, 16, 16)
BOUNDS = ((0.5, 12), (10, 120), (0, 2), (10, 400), (-8, 8), (-8, 8))

# BeamNG.drive 0.40.6, CLOUDS_W.md section 4. The first four share the singleton.
SIGNATURES = {
    "regenerateWeatherMap": ep._pat(
        "48 8b 05 ?? ?? ?? ?? 48 85 c0 74 16 48 8b 90 20 04 00 00 48 85 d2 74 0a 89 88 fc "
        "04 00 00 c6 42 01 01 c3"
    ),
    "setWeatherOffsetKm": ep._pat(
        "48 8b 15 ?? ?? ?? ?? 48 85 d2 74 2a 48 8b 92 20 04 00 00 48 85 d2 74 1e f2 0f 10 "
        "01 f2 0f 11 42 04 8b 41 08 89 42 0c f2 0f 10 01 f2 0f 11 42 10 8b 41 08 89 42 18 "
        "c3"
    ),
    "getWeatherOffsetKm": ep._pat(
        "48 8b 05 ?? ?? ?? ?? 48 85 c0 74 1f 48 8b 80 20 04 00 00 48 85 c0 74 13 f2 0f 10 "
        "40 04 8b 40 0c f2 0f 11 01 89 41 08 48 8b c1 c3"
    ),
    "settings accessor": ep._pat(
        "48 8b 05 ?? ?? ?? ?? 48 85 c0 74 07 48 05 28 04 00 00 c3 c3"
    ),
    "ensureResources": ep._pat(
        "40 53 48 83 ec 20 41 80 78 01 00 48 8b d9 74 0b 41 80 78 02 00 74 04 b0 01 eb 02 "
        "32 c0 80 39 00 75 0c 0f b6 49 02 84 c0 74 1d 84 c9 75 1d c6 03 01 48 8b cb 84 c0 "
        "74 39 e8 ?? ?? ?? ?? c6 43 01 00 48 83 c4 20 5b c3 84 c9 75 e3 48 83 7b 38 00 74 "
        "dc 48 83 7b 40 00 74 d5 80 7b 01 00 74 1b 48 8b cb e8 ?? ?? ?? ?? c6 43 01 00 48 "
        "83 c4 20 5b c3 e8 ?? ?? ?? ?? c6 43 01 00 48 83 c4 20 5b c3"
    ),
    "regen head": ep._pat(
        "48 89 5c 24 10 48 89 74 24 18 48 89 7c 24 20 55 41 56 41 57 48 8d 6c 24 b9 48 81 "
        "ec e0 00 00 00 4d 8b f8 4c 8b f2 48 8b f9 33 db 48 39 59 48 75 53 48 8d 15 ?? ?? "
        "?? ?? 48 8d 4d 67 e8 ?? ?? ?? ?? 90 89 5c 24 38 c7 44 24 30 01 00 00 00 48 8d 45 "
        "67 48 89 44 24 28 48 8d 05 ?? ?? ?? ?? 48 89 44 24 20 ba 00 08 00 00 41 b9 0b 00 "
        "00 00"
    ),
}
# onRemove: compares the object id, then the singleton; clears both globals on removal.
LAYER_ID = ep._pat("8b 86 a0 00 00 00 39 05 ?? ?? ?? ?? 75 1e 48 39 35 ?? ?? ?? ?? "
                   "c7 05 ?? ?? ?? ?? ff ff ff ff 75 0b 48 c7 05 ?? ?? ?? ?? 00 00 00 00")

# The field-argument and label LEAs in the CloudLayer ImGui panel. Validate the labels through their RIP references.
PANEL_FIELDS = {
    b"Layer height (km)": "48 8d 53 30 0f 28 de 89 74 24 28 48 8d 0d ?? ?? ?? ??",
    b"Max distance (km)": "48 8d 53 3c 41 0f 28 d4 89 74 24 28 48 8d 0d ?? ?? ?? ??",
    b"Density scale": "48 8d 53 40 89 74 24 28 0f 28 de 48 89 6c 24 20 0f 57 d2 48 8d 0d ?? ?? ?? ??",
    b"Weather scale (km)": "48 8d 53 5c 41 0f 28 d4 89 74 24 28 48 8d 0d ?? ?? ?? ??",
    b"Weather Offset": "48 8d 53 60 45 33 c9 48 8d 0d ?? ?? ?? ??",
}


def _contains(sections, base, addr, size, name, flags):
    return any(s == name and ch & flags == flags and base + rva <= addr
               and addr + size <= base + rva + n for s, rva, n, ch in sections)


def locate(read, base, sections, code=None):
    """Find data addresses from relocated code (code: the .text already read, enginepatch.read_image). A missing or
    ambiguous signature leaves the game stock."""
    try:
        _, rva, n, _ = next(s for s in sections if s[0] == ".text")
    except StopIteration:
        raise ValueError("no .text section") from None
    va = base + rva
    if code is None:
        code = read(va, n)
    if len(code) != n:
        raise ValueError("truncated .text section")
    hits = {}
    for name, pat in SIGNATURES.items():
        found = []
        m = pat.search(code)
        while m:
            found.append(m.start())
            m = pat.search(code, m.start() + 1)
        if len(found) != 1:
            raise ValueError(f"{name}: {len(found)} matches")
        hits[name] = found[0]
    layer, *others = (ep._rip(code, hits[name], 3, 7, va) for name in list(SIGNATURES)[:4])
    if any(target != layer for target in others):
        raise ValueError("CloudLayer accessors disagree on the singleton")
    ids = [m.start() for m in LAYER_ID.finditer(code)
           if ep._rip(code, m.start() + 14, 3, 7, va) == layer
           and ep._rip(code, m.start() + 33, 3, 11, va) == layer]
    if len(ids) != 1:
        raise ValueError(f"CloudLayer id reference: {len(ids)} matches")
    at = ids[0]
    layer_id = ep._rip(code, at + 6, 2, 6, va)
    if (layer % 8 or layer_id % 4 or ep._rip(code, at + 21, 2, 10, va) != layer_id
            or not _contains(sections, base, layer, 8, ".data", 0x80000000)
            or not _contains(sections, base, layer_id, 4, ".data", 0x80000000)):
        raise ValueError("unexpected CloudLayer globals")
    # The five label/offset pairs must occur in one ordered group in the native panel.
    field_sites = []
    for label, spec in PANEL_FIELDS.items():
        label += b"\0"
        sites = []
        for m in ep._pat(spec).finditer(code):
            label_va = ep._rip(code, m.end() - 7, 3, 7, va)
            if _contains(sections, base, label_va, len(label), ".rdata", 0x40000000) \
                    and read(label_va, len(label)) == label:
                sites.append(m.start())
        if len(sites) != 1:
            raise ValueError(f"CloudLayer panel {label[:-1].decode()}: {len(sites)} matches")
        field_sites += sites
    if field_sites != sorted(field_sites) or field_sites[-1] - field_sites[0] > 0x200:
        raise ValueError("CloudLayer panel field layout changed")
    return layer, layer_id, {name: va + at for name, at in hits.items()}


def parse_ctl(raw):
    """The same fixed-size record and clamps as bngearth_cloudctl.h."""
    if len(raw) != RECORD.size:
        return None
    magic, mask, *values = RECORD.unpack(raw)
    if magic != b"BNC1" or not 0 < mask <= 31 or not all(map(math.isfinite, values)):
        return None
    return mask, tuple(struct.pack("<f", max(lo, min(hi, v))) for v, (lo, hi) in zip(values, BOUNDS))


def read_ctl(path):
    try:
        st = os.lstat(path)
        if (not stat.S_ISREG(st.st_mode) or st.st_size != RECORD.size
                or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as f:
            actual = os.fstat(f.fileno())
            if stat.S_ISREG(actual.st_mode) and actual.st_size == RECORD.size and os.path.samestat(st, actual):
                return parse_ctl(f.read(RECORD.size + 1))
    except OSError:
        pass
    return None


def primary_vtable(read, base, sections, vt):
    """MSVC x64 RTTI: vtable[-1] points to the complete-object locator of the primary CloudLayer table."""
    if vt % 8 or not _contains(sections, base, vt - 8, 16, ".rdata", 0x40000000):
        return False
    locator, first = struct.unpack("<QQ", read(vt - 8, 16))
    if (not _contains(sections, base, locator, 24, ".rdata", 0x40000000)
            or not _contains(sections, base, first, 1, ".text", 0x20000000)):
        return False
    version, offset, _, type_rva, _, self_rva = struct.unpack("<6I", read(locator, 24))
    name = b".?AVCloudLayer@engine@@\0"
    addr = base + type_rva + 16
    return (version == 1 and offset == 0 and base + self_rva == locator
            and _contains(sections, base, addr, len(name), ".data", 0x40000000)
            and read(addr, len(name)) == name)


class CloudCtlWin:
    def __init__(self, proc, user_dir, log):
        self.p, self.user_dir, self.log = proc, user_dir, log
        self.path = os.path.join(user_dir, "temp", CTL_FILE)
        self.owner = None
        self.saved = {}
        self.vtable = None
        self.status = None
        self.on = None

    def apply(self, image=None):
        """image: enginepatch.read_image's (the game's code shared with dtsmooth), else read here."""
        self.base, self.sections, code, _ = image if image is not None else ep.read_image(self.p)
        self.layer, self.layer_id, _ = locate(self.p.read, self.base, self.sections, code)

    def report(self, msg):
        if msg == self.status:
            return
        self.status = msg
        if self.log:
            self.log(f"[enginepatch] cloudctl: {msg}")
        else:
            print(f"[enginepatch] cloudctl: {msg}", file=sys.stderr)
        ep.write_status(self.user_dir, STATUS_FILE, msg)

    def identity(self):
        addr, = struct.unpack("<Q", self.p.read(self.layer, 8))
        obj_id, = struct.unpack("<I", self.p.read(self.layer_id, 4))
        if not addr or obj_id == 0xffffffff or addr % 8:
            return None
        vt, = struct.unpack("<Q", self.p.read(addr, 8))
        actual_id, = struct.unpack("<I", self.p.read(addr + 0xa0, 4))
        renderer, = struct.unpack("<Q", self.p.read(addr + 0x420, 8))
        if actual_id != obj_id or not renderer:
            return None
        if self.vtable is None and primary_vtable(self.p.read, self.base, self.sections, vt):
            self.vtable = vt
        if (vt != self.vtable or self.p.read(self.layer, 8) != struct.pack("<Q", addr)
                or self.p.read(self.layer_id, 4) != struct.pack("<I", obj_id)):
            return None
        return addr, obj_id

    def update(self, wanted):
        mask, values = wanted if wanted else (0, ())
        if not mask and not self.saved:
            return "stock"
        current = self.identity()
        if current is None:
            # The layer can disappear between polls. Keep the snapshot until we can identify its replacement.
            return "ready (waiting for a valid CloudLayer)"
        if current != self.owner:
            self.saved.clear()
            self.owner = current
        addr = current[0]
        data = self.p.read(addr + OFFSETS[0], OFFSETS[-1] + 4 - OFFSETS[0])
        for i, (offset, bit) in enumerate(zip(OFFSETS, BITS)):
            if mask & bit and i not in self.saved:
                if not math.isfinite(struct.unpack_from("<f", data, offset - OFFSETS[0])[0]):
                    return "not applied: invalid stock CloudLayer settings"
        for i, (offset, bit) in enumerate(zip(OFFSETS, BITS)):
            use = mask & bit
            if not use and i not in self.saved:
                continue
            off = offset - OFFSETS[0]
            have = data[off:off + 4]
            take = values[i] if use else self.saved[i]
            if have != take:
                if self.identity() != current:
                    return "ready (CloudLayer changed during update)"
                if use and i not in self.saved:
                    self.saved[i] = have   # WPM could report a partial write
                self.p.write(addr + offset, take)
                if self.identity() != current:
                    return "ready (CloudLayer changed after write)"
            if not use:
                del self.saved[i]
        return "applied (BeamNG.Earth level; launcher patch)" if mask else "stock (settings restored)"

    def tick(self, on):
        if self.on != on:
            self.on = on
            self.status = None           # fresh status for this level, even when stock
        wanted = read_ctl(self.path) if on else None
        try:
            state = self.update(wanted)
        except OSError:
            # A read or write of the layer failed (it can be going away under us): as the Linux library, waiting for
            # a valid CloudLayer, not a failed patch. The snapshot is kept for the next poll.
            state = "ready (waiting for a valid CloudLayer; memory access failed)"
        if state == "stock":
            state = "ready (stock; no valid control record)" if on else "ready (stock outside the BeamNG.Earth level)"
        self.report(state)
