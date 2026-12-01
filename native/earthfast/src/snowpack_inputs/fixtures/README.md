# Snowpack input fixtures

These fixtures are synthetic. Their dimensions and layouts match the inputs used by
the builder. No provider bytes are included.

- `f001.idx` and `f001.grib2` describe one NOAA-shaped lead. The GRIB2
  file has constant fields, an extra instantaneous PRATE record, and a lossless
  JPEG2000 temperature field with one pixel raised by 1 K. Headers were written
  from the GRIB2 templates. Pillow 13 and OpenJPEG wrote the JPEG2000 codestream.
- `ims2026060_1km_GIS_v1.3.tif.gz` contains a sparse 24576 × 24576 polar
  stereographic TIFF. The first two rows exercise all five class codes. The tags
  describe the full 1 km IMS grid.
- `gibs.png` is an indexed 512 × 512 PNG. Its first row has snow, bare land,
  a cloud flag, and a water flag under the test palette.
