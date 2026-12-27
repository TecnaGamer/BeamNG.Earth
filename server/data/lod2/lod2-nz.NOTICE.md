# lod2-nz: New Zealand's measured roofs

One record per building (position, roof shape, height, roof height, roof colour; no geometry), made by
`tools/build_lidar_roofs.py` (2026-12-22) and read by `server/lod2roofs.py`.

Made from, all CC BY 4.0 and credited as "roof:lidar-nz" (server/credits.py):

- Toit\u016b Te Whenua Land Information New Zealand (LINZ) 1 m lidar surface and terrain models (`s3://nz-elevation`), with the
  councils that commissioned each survey (named in each survey's STAC collection): 106 surveys, newest first, with
  LINZ's national 1 m mosaic as the last fallback.
- LINZ NZ Building Outlines (the outlines measured; none are kept).
- LINZ aerial photos (`s3://nz-imagery`, the flights of `server/nzortho_index.json.gz`): each roof's colour.

Changed data: the heights, shapes and colours are measured from those models and photos. Covered: all of New Zealand
where a lidar survey exists (3.2 million outlines measured, 2,446,571 buildings kept, 402 shards); buildings with no
survey under them are predicted as before.
