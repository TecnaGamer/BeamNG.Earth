# Measured roofs: licences of the source models

The roof shards (`server/lod2roofs.py`, built by `tools/build_lod2_roofs.py`) hold one small record per building: its
centre, roof shape, height, roof height and ridge direction. That is changed data from the survey offices' LoD2 models,
so each office's terms apply to what is published. Read on 2026-12-27. "GovData" is the office's own catalogue entry for
the LoD2 data as <https://www.govdata.de> lists it.

All allow commercial use, changed data and passing it on; none asks for the same licence or forbids changes. In the terms
of the project's licence reviews every one is "permitted", as long as the credit is shown.

| State | Licence | Credit the office asks for | Where it says so |
|---|---|---|---|
| Baden-Württemberg | dl-de/by-2-0 | „Datenquelle: LGL, www.lgl-bw.de, dl-de/by-2-0“ | [LGL, Open Data, "Rechtliches"](https://www.lgl-bw.de/Produkte/Open-Data/) |
| Bavaria | CC BY 4.0 | "Bayerische Vermessungsverwaltung – www.geodaten.bayern.de" | [terms](https://www.geodaten.bayern.de/odd/m/3/html/nutzungsbedingungen.html); the [product list](https://geodaten.bayern.de/opengeodata/json/opengeodata_datensaetze.json) gives CC BY 4.0 for `lod2` (not BY-ND) |
| Berlin | dl-de/zero-2.0 | none | [the LoD2 feed's rights](https://gdi.berlin.de/data/a_lod2/atom/0.atom) and [record](https://gdi.berlin.de/geonetwork/srv/api/records/3c7c49af-00a4-3bcd-bc00-20e7f0f1b7bf) |
| Brandenburg | dl-de/by-2-0 | „© GeoBasis-DE/LGB“ | [BbgGeoNutzV § 3](https://bravors.brandenburg.de/verordnungen/bbggeonutzv) |
| Bremen | CC BY 4.0 | "Landesamt GeoInformation Bremen" | GovData, `3d-gebaudemodell-lod2-land-bremen` |
| Hamburg | dl-de/by-2-0 | "Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung (LGV)" | GovData, `3d-gebaudemodell-lod2-de-hamburg` |
| Hesse | dl-de/by-2-0 (see below) | no wording given: name the office, "HVBG Hessen" | GovData, `3d-gebaudemodell-he-lod2` |
| Lower Saxony | CC BY 4.0 | "Quelle: LGLN 2024 (Jahr des letzten Datenbezugs)" | GovData, `3d-gebaudemodelle-lod1-und-lod2`; [LGLN, June 2024](https://www.lgln.niedersachsen.de/download/209254/Folien_OpenData-Veranstaltung_06-2024.pdf): CC BY 4.0 from 2024-06-09 |
| Mecklenburg-Vorpommern | CC BY 4.0 | "© GeoBasis-DE/M-V (Jahr der letzten Datenlieferung)", clearly visible, on changed data too | [the building models' feed](https://www.geodaten-mv.de/dienste/gebaeude_atom) |
| North Rhine-Westphalia | dl-de/zero-2.0 | none | GovData, `3d-gebaudemodell-nw-lod28b9df` |
| Rhineland-Palatinate | dl-de/by-2-0 | "©GeoBasis-DE / LVermGeoRP\<Jahr des Datenbezugs>, dl-de/by-2-0, www.lvermgeo.rlp.de [Daten bearbeitet]" | [LVermGeo RP, Open Data](https://lvermgeo.rlp.de/geodaten-geoshop/open-data) |
| Saarland | dl-de/by-2-0 | "© GeoBasis DE/LVGL-SL (Jahr)" | GovData, `inspire-sl-gebaude-3d-lod2` (the INSPIRE form of the LoD2 data) |
| Saxony | dl-de/by-2-0 | "GeoSN" | GovData, "Digitales 3D-Stadtmodell, Freistaat Sachsen" |
| Saxony-Anhalt | dl-de/by-2-0 | "© GeoBasis-DE / LVermGeo ST" | GovData, "3D-Gebäudemodelle LoD2 Sachsen-Anhalt" |
| Schleswig-Holstein | CC BY 4.0 | "©GeoBasis-DE/LVermGeo SH/CC BY 4.0", changed data "(Quelle verändert)", with a link to the dataset | [LVermGeo SH, terms](https://geodaten.schleswig-holstein.de/gaialight-sh/_apps/dladownload/lizenz.html) (**read through a search result only**: the server did not answer us) |
| Thuringia (not in the 15 states built so far) | CC BY 4.0 | "© GDI-Th" | GovData, `3d-gebaudemodelle` |

What the two licences with a credit ask for besides the name:

- [dl-de/by-2-0](https://www.govdata.de/dl-de/by-2-0), points 2 and 3: the note "dl-de/by-2-0" with a link to the licence
  text, a link to the dataset where the office gives one, and a note that the data was changed.
- [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): a link to the licence and a note that the data was changed.

The settings page shows the short credits (`server/credits.py`, `roof:lod2-de`). The links and the years belong in
`lod2/r3/ATTRIBUTION.md` on the data site (Pages and, beside the shards, the tile host); `lod2/ATTRIBUTION.md` is that of the
shards released versions before r3 read.

## Open points

- **Hesse** gives two answers: the LoD2 model's own entries say dl-de/by-2-0, its INSPIRE form (made from the same
  models) dl-de/zero-2.0. We credit it as by-2-0, which satisfies both.
- **Schleswig-Holstein**: open the terms page once from another network before its data is published.
- **Saarland**: `tools/build_lod2_roofs.py` has no Saarland source yet. Its rows need the source address and the import
  code before they can be published.
- Switzerland, Estonia and Vienna: see `CREDITS.md`. They were not read again here.

## Publishing new shards

1. The files arrive as one folder per country, `lod2/r3/`, with a SHA-256 list
   (`python tools/check_lod2_shards.py lod2/r3 --write-sums SHA256SUMS`). Rows of importer 2 are as good as those of
   importer 3 (`ACCEPTED` in `tools/build_lod2_roofs.py`); the manifest names each state's. Where the shards were made,
   `--imports <BNE_LOD2_ROOT>` names the tiles that were not there and still count as done.
2. `python tools/check_lod2_shards.py lod2/r3 --sums SHA256SUMS --published <today's lod2 folder>` finds nothing wrong.
   The folder needs today's `manifest.json` too: a state that is lost is found by it.
   It refuses a state the credits do not name: add Saarland ("(c) GeoBasis DE/LVGL-SL, dl-de/by-2-0") and
   Schleswig-Holstein ("(c) GeoBasis-DE/LVermGeo SH, CC BY 4.0") to `server/credits.py` in the same change that switches
   Germany.
3. Look at a few places in the game with `BNE_LOD2_DIR` set to the folder that holds `lod2/`.
4. With the owner's go: `ATTRIBUTION.md` and the shards first, the manifest last (the data repo's `lod2-r3.yml`, then
   `rail.yml` with `site_only`: its README, "lod2/r3/"). Never two builds
   of one revision on the same day: `built` is the date, and players keep the shards of the first.
5. Raise that country's `rev` in `server/lod2roofs.SOURCES` to `BUILD_REV`. Until then every player keeps today's roofs.
