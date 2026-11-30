#!/usr/bin/env python3
"""Copy GeoPackage WKB from a local coverage.gpkg or source tarball into a DPC1 file.

dempack handles the geometry, CRS conversion and rasterisation. This tool only
unwraps the tar/SQLite/GeoPackage containers and records the GeoPackage checksum.
"""
import argparse
from contextlib import closing
import hashlib
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import struct
import tarfile
import tempfile


def quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def export(gpkg, output):
    with gpkg.open("rb") as stream:
        md5 = hashlib.file_digest(stream, "md5").digest()
    with closing(sqlite3.connect(gpkg.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = db.execute(
            "SELECT c.table_name, c.column_name, c.srs_id, s.organization, s.organization_coordsys_id "
            "FROM gpkg_geometry_columns c JOIN gpkg_spatial_ref_sys s ON c.srs_id=s.srs_id "
            "WHERE upper(c.geometry_type_name) IN ('POLYGON','MULTIPOLYGON','GEOMETRY') "
            "ORDER BY c.table_name"
        ).fetchall()
        if len(rows) != 1:
            raise ValueError("expected exactly one polygon coverage layer")
        table, column, local_srs, organization, epsg = rows[0]
        if organization.upper() != "EPSG" or epsg not in (4326, 3857):
            raise ValueError(f"unsupported coverage CRS {organization}:{epsg}")
        out = output.open("xb")
        try:
            with out:
                out.write(b"DPC1" + struct.pack("<I", epsg) + md5)
                sql = f"SELECT {quote(column)} FROM {quote(table)} WHERE {quote(column)} IS NOT NULL ORDER BY rowid"
                for (blob,) in db.execute(sql):
                    if len(blob) < 8 or blob[:3] != b"GP\0":
                        raise ValueError("invalid GeoPackage geometry header")
                    flags = blob[3]
                    if flags & 16:
                        continue
                    srs = int.from_bytes(blob[4:8], "little" if flags & 1 else "big", signed=True)
                    if srs != local_srs or flags & 224:
                        raise ValueError("invalid or extended GeoPackage geometry")
                    envelope = (0, 4, 6, 6, 8)
                    layout = (flags >> 1) & 7
                    if layout >= len(envelope) or len(blob) <= 8 + 8 * envelope[layout]:
                        raise ValueError("invalid GeoPackage envelope")
                    wkb = blob[8 + 8 * envelope[layout]:]
                    out.write(struct.pack("<I", len(wkb)))
                    out.write(wkb)
                out.write(b"\0" * 4)
        except BaseException:
            output.unlink()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.source.suffix.lower() == ".gpkg":
        export(args.source, args.output)
        return
    with tempfile.TemporaryDirectory(prefix="dempack-coverage-") as work:
        gpkg = Path(work) / "coverage.gpkg"
        with tarfile.open(args.source, "r|*") as source:
            for member in source:
                if member.isfile() and PurePosixPath(member.name).name == "coverage.gpkg":
                    with gpkg.open("wb") as out, source.extractfile(member) as content:
                        shutil.copyfileobj(content, out)
                    break
            else:
                raise ValueError("no coverage.gpkg in source tarball")
        export(gpkg, args.output)


if __name__ == "__main__":
    main()
