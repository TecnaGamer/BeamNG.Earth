#!/usr/bin/env python3
"""Stage Mapterhorn's release list locally, or check the live version for drift.

The original JSON includes every archive's metadata. Only this file is downloaded.
Use --source FILE to stage a saved upstream list after the live version advances.
--out refuses (exit 2) a list any client would refuse, the client's own checks (dem.check_release_list: its size cap
mtarchive.LIST_MAX_BYTES, the zoom-6 entries' max_zoom and tile names, ...): the client would read no regional
archive for that release, so it must not be activated (docs/HOSTING.md). Run it with the project's Python (the
server's native module).
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import mtrelease

MAX_LIST_BYTES = 64 << 20


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path, help="stage the file under this CDN root directory")
    action.add_argument("--check", action="store_true", help="report drift (exit 1), or a match (exit 0)")
    parser.add_argument("--release", default=mtrelease.pinned_release(), help="expected release (default: active pin)")
    parser.add_argument("--source", type=Path, help="read a local copy of the upstream list")
    args = parser.parse_args(argv)
    if not mtrelease.release_ok(args.release):
        parser.error(f"invalid release {args.release!r}")
    try:
        if args.source is None:
            request = urllib.request.Request(mtrelease.COVERAGE_URL, headers={"User-Agent": "BeamNG.Earth-mirror/1"})
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(MAX_LIST_BYTES + 1)
            if len(body) > MAX_LIST_BYTES:
                raise ValueError(f"list larger than {MAX_LIST_BYTES >> 20} MiB")
        else:
            body = args.source.read_bytes()
        doc = json.loads(body)
        version = doc.get("version") if isinstance(doc, dict) else None
        if not mtrelease.release_ok(version):
            raise ValueError("missing or invalid list version")
        if version != args.release:
            print(f"Mapterhorn list version {version} differs from pin {args.release}", file=sys.stderr)
            return 1
        if args.check:
            print(f"Mapterhorn list matches pin {version}")
            return 0

        # (the client's own checks of the list, its size cap included: dem.check_release_list, one function, not a
        # copy; a list it refuses is refused by every client, whole, so it is never staged: Codex r205n)
        import dem
        import fast
        import mtarchive
        try:
            doc = dem.check_release_list(body, version)[0]
        except fast.NativeMissing as e:
            raise ValueError(f"the client's checks need the native module: {e}") from None
        except ValueError as e:
            raise ValueError(f"{e}: every client would reject this list, this release must not be activated") from None
        items = doc["items"]
        archives = mtarchive.archives_of(doc)
        regions = sum(str(item.get("name", "")).startswith("6-") for item in items)
        if not archives or len(archives) != regions:
            raise ValueError("incomplete regional archive metadata")
        path = args.out / mtrelease.LIST_PATH.format(release=version)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        try:
            with tmp:
                tmp.write(body)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        print(f"Staged {path} ({len(archives)} regional archives)")
        return 0
    except (OSError, ValueError, TypeError, RecursionError) as e:
        parser.exit(2, f"Mapterhorn list: {e}\n")


if __name__ == "__main__":
    sys.exit(main())
