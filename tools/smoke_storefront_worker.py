"""Offline worker smoke; run via the bundle's launcher, never its normal startup.

Frozen CI/release binary: BeamNG.Earth.exe --run-addon <this-file>
Source package: python <unpacked>/launcher.py --run-addon <this-file> <unpacked>
The archive, worker and outputs live in a temporary directory, not a BeamNG profile.
"""
import io
import json
from pathlib import Path
import sys
import tempfile
import zipfile


def main():
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(sys.argv[1]) / "server"))
    from PIL import Image
    import storefrontpack

    with tempfile.TemporaryDirectory(prefix="storefront-worker-smoke-") as tmp:
        root = Path(tmp)
        archive = root / "pack.zip"
        pixels = io.BytesIO()
        Image.new("RGB", (16, 8), (80, 90, 110)).save(pixels, "PNG")
        with zipfile.ZipFile(archive, "w") as pack:
            pack.writestr("sample.png", pixels.getvalue())
            pack.writestr("pack.json", json.dumps({"version": 1, "chains": {}, "sites": []}))
        selected = storefrontpack._load(archive, root)
        assert (selected.folder / "sample.png").read_bytes() == pixels.getvalue()
        assert storefrontpack._load(archive, root).digest == selected.digest
    print("Packaged storefront worker smoke passed (no server or game started).")


if __name__ == "__main__":
    main()
