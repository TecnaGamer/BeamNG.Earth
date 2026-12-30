# Slovak road signs

Everything here applies to country `SK` only; US and other European countries' output is unchanged.

## What this covers

| Feature | What the game shows | Rule | Where in the code |
| --- | --- | --- | --- |
| Legal speed defaults | Unsigned roads drive and post 50 km/h in built-up areas, 90 km/h outside them, and 130 km/h on motorways | Zákon č. 8/2009 Z. z. § 16 | `navgraph.LEGAL_KMH`, `speedsigns.LAWS` |
| Speed-limit discs (`SK:253`) | Standard Vienna white disc with red ring and black numerals (`vienna` style) | Vyhláška MV SR č. 30/2020 Z. z. | `speedsigns.py` (`STYLE_VIENNA`, `LAWS`) |
| Ordinary road signs | White-field Vienna Convention shapes (`vienna_w` shared atlas): give way (`201`/`P1`), stop (`202`/`P2`), no entry (`230`/`B2`), motorway/end (`309`/`310`), living street, one-way, dead end, crossings, roundabouts, curves, tunnel, parking, bus stop | Vyhláška MV SR č. 30/2020 Z. z. | `server/data/sign_systems.json` (`SK` row) |
| Urban / town limits (`SK:305` / `SK:306`) | White rounded rectangle, thin black inner border, bold uppercase black municipality name (e.g. `BRATISLAVA`, `ŽILINA`), red diagonal slash on exit. Uses bundled `Overpass-Bold.ttf` (with `FiraSansCondensed-Medium.ttf` fallback), covering all Slovak diacritics (`á, ä, č, ď, é, í, ĺ, ľ, ň, ó, ô, ŕ, š, ť, ú, ý, ž` and uppercase) | Vyhláška MV SR č. 30/2020 Z. z. | `server/townentry.py` (`PLAINS["SK"]`, `_sk_font`) |
| Direction boards & route shields | Green `#007A3D` motorway boards with white border/text (`D1`–`D4`), blue boards for expressways / 1st- and 2nd-class roads (`R1`–`R8`, `18`, `61`) and urban approaches; red shields for `D`/`R` routes, blue shields for 1st/2nd-class numbered routes, green shields for E-roads | Vyhláška MV SR č. 30/2020 Z. z. | `server/data/dirsigns_styles.json` (`SK` row) |
| OSM `traffic_sign` code mapping | Decree 30/2020 numeric codes and legacy 9/2009 codes (`P1`, `P2`, `P8`, `P9`, `B1`, `B2`) mapped to `sign_roles.json` roles | Vyhláška MV SR č. 30/2020 Z. z. | `server/data/sign_osm_codes.json` (`SK` row) |
| Country detection | Existing offline Overture border lookup (`country_bands.bin`) already identifies `SK` | — | `server/countrybounds.py`, `navgraph.border_country` |
| Existing `SK` support (unchanged) | Delineators (`SK-TP105-2022`), stop signs (`eu_stop_sk`), red-yellow signals, Slovak station labels (`Železničná stanica`, `Odchody`) | — | `delineatorprofiles.py`, `eu_stop_models.json`, `navgraph.py`, `railstationsign.py`, `busstationsign.py` |

## Typography & Slovak diacritics

`D-DIN.ttf` and `D-DINCondensed.ttf` are missing 14 Slovak characters (`čďĺľňŕťČĎĹĽŇŔŤ`). For `SK`, `townentry._sk_font` uses the already-bundled `server/data/fonts/Overpass-Bold.ttf` (with `FiraSansCondensed-Medium.ttf` fallback), and `dirsigns.py` already uses the same two files; both have all Slovak letters (`áäčďéíĺľňóôŕšťúýžÁÄČĎÉÍĹĽŇÓÔŔŠŤÚÝŽ`). Town signs draw these letters as the font has them (`Ľ` in its own shape), where other countries' signs draw a plain letter and its accent. A name in Cyrillic (a Rusyn village's) takes the system's typeface, as in any other country.

## Known limits

- **Places snapshot for direction boards:** `server/data/places_2026-11-18.0.json.gz` (pinned by `dirsigns.PLACES_SHA256`) currently contains only `DE`, `PL`, `UA`, and `CZ` (`0` Slovak places). Live directional boards in Slovakia will appear once a snapshot including `SK` is built with `python tools/build_places.py --countries DE,PL,UA,CZ,SK`.
- **Atlas capacity:** `server/data/sign_roles.json` (`8×16 = 128` cells) is full (`0..127`), so `SK` reuses the existing `vienna_w` cells without modifying the atlas image or native Rust kernels.
- **End-of-speed-limit discs (`SK:263`):** The native `speed_sign_place` / `speed_sign_mesh` kernel posts speed limits (`SK:253` style) but does not emit grey end-of-limit discs.
- **OSM `traffic_sign` code wiring:** `server/signcodes.py` parses `SK:...` tags cleanly, but live sign tiles currently infer signs from road ways and infrastructure points rather than reading `traffic_sign` node tags outside the FR/DE lane shards.
- **Primary-text verification:** `SK` rows in `sign_osm_codes.json` (`verified: []`), `dirsigns_styles.json` (`verified: false`), and `sign_systems.json` (`lateral`, `mount`, `gap_m`, `order` inherited from `CZ`) should be double-checked against the official text of Vyhláška MV SR č. 30/2020 Z. z. on `slov-lex.sk`.
- **Town sign look:** capitals and the black inner border are taken from the author's reading of the decree; `docs/EUROPE_INFRASTRUCTURE.md` lists a blue border for Slovakia. To compare with photos.
- **In-game verification:** Not yet driven in BeamNG.drive.
