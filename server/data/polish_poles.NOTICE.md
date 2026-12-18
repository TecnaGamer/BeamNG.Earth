# Polish power supports

Source: Główny Urząd Geodezji i Kartografii (GUGiK) / Geoportal. BeamNG.Earth
processed the BDOT10k point layer and PRG national boundary retrieved on 2026-11-28.

For `polish_poles.npz`, the builder selected active power supports from BDOT10k,
reprojected and deduplicated their coordinates, and indexed the PRG boundary
in quarter-degree cells. The snapshot contains 154,651 distinct support locations.

GUGiK states that BDOT10k is free to use for any purpose. The agency names no
licence on its [BDOT10k data page](https://www.geoportal.gov.pl/en/data/topographic-objects-database-bdot10k/).
The official download links, checksums and rebuild instructions are in
[SOURCES.md](../../SOURCES.md#polish-power-supports).
