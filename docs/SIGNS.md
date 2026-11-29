# Signs

Town, direction and road signs, their sources and the coverage checks behind them.

## European Town Signs — Composition and Limitations

This revision covers all **56 countries and territories already selectable** in the European kit, including microstates, the British Isles and the Caucasus countries.

Each country now has an explicit composition profile. These are documented visual variants, not certified reproductions of every sign, region or historical period.

## What Changes

- Width is calculated from the actual glyph outlines of the selected font.
- Height, margins, border, corner radius and letter height are defined by national sign family. The shared 70 cm rectangle used by almost every country is eliminated.
- Local capitalization is preserved; German, Austrian, Dutch, Belgian and Romanian place names are no longer systematically converted to uppercase.
- Long names first increase the sign's width. A slight uniform font reduction, followed by line wrapping at spaces or hyphens, prevents compressed lettering. Exceptionally long words may span multiple lines.
- Text is centered using visible ink bounds, including accents and descenders. Letters are not subjected to additional horizontal distortion.
- Rounded metal frames have realistic thickness; poles follow the actual height of the sign. The width used for road-clearance checks is taken from the final mesh.
- Exit signs use a bounded diagonal bar, French direction panels are only displayed when an actual D-series reference is available, and national silhouettes are simplified.
- Existing direction-sign materials and metrics are preserved. A single shared 4096 × 2048 pixel atlas serves all place names: no per-city texture files and no system-font loading in-game.
- The cache signature includes the composition and atlas coordinates. After a restart, affected tiles are rebuilt; downloaded data is not deleted.

## Typography

| Usage | Bundled font file | Status |
| --- | --- | --- |
| Sweden | Tratex Vit, provided by Transportstyrelsen | Actual authority-provided font file, intended for illustrations. |
| United Kingdom and related families | AG Transport Heavy | Reconstruction of DfT drawings, with Crown/OGL provenance. Does not claim to reproduce ANWB-C or every local variant. |
| Spain | CCRIGE, Javi Casas | Free digitization of Spanish sign lettering, SIL OFL 1.1. |
| Norway | Trafikk Regular, Aitor | Free interpretation of Norwegian specifications; some letters are intentionally modified. |
| France | Typoroute 2002 L1 100, Gwenaël Jouvin | Digitization of the regulated L1 alphabet, SIL OFL 1.1. The original TTF is preserved, including its kerning and contextual hyphens; the author identifies it as a test version. |
| Germany and several continental families | D-DIN | **DIN-inspired substitute**, not a DIN 1451 certification. |
| Poland | D-DIN Expanded | **Substitute**, not Drogowskaz. The digitization found includes additional author-notification requirements; it is not bundled. |
| Austria, Slovakia | D-DIN | **Substitute**, not TERN, which is available under a commercial license. |
| Switzerland | D-DIN | **Substitute**, not ASTRA Frutiger. |
| Other alphabets and missing glyphs | DejaVu Sans | Unicode fallback; accents, Cyrillic, Greek, Armenian and Georgian are preserved where available. |

Sources and licensing terms accompany the files in `tools/fonts/town/` and the mod documentation in `regional_signs/TOWN-FONTS-NOTICE.md`. The `docs/TOWN_SIGN_COVERAGE.json` file specifies each country's profile and verification level. Mentioning a national alphabet in the list does not mean that its exact digital version is included.

France now uses Typoroute L1 for EB10/EB20 signs and D-series direction panels. Advance widths, kerning pairs and the contextual hyphen variant come from the original font file. Optional SUR/SOUS ligatures remain disabled to preserve the supplied place name. Textures are generated without horizontal distortion. See [the author's repository](https://framagit.org/gwenj/typoroute).

## Secondary Names and Variants

German, Austrian and Dutch reference examples sometimes include a municipality, district or other secondary line. The engine supports up to two explicit `admin_lines`, rendered smaller than the main name. **The currently bundled town data does not contain this administrative information**: it is neither inferred nor fabricated. The smaller lines visible in some demonstration cards come exclusively from the reference photographs.

The Polish green E-17a sign identifies a locality; the white D-42 sign with a built-up-area silhouette marks a built-up area. This revision improves E-17a/E-18a and does not merge them with D-42. Scandinavian and Baltic blue place-name signs also remain distinct from regulatory built-up-area signs.

In Switzerland and Liechtenstein, blue/white variants follow the available road class. In Turkey, identified villages and hamlets receive a white variant, while other localities receive a blue variant. The Romanian speed banner is displayed only when that specific variant is explicitly requested, not based on a road's speed limit alone. No navigation speeds are changed.

Translations, missing bilingual names, coats of arms, population figures, district names and twin-town signs are not generated. Observed French sign locations continue to come from their mapped data; elsewhere, built-up-area transitions remain estimated as before. The graphical redesign does not turn these estimates into an exact inventory of installed signs.

## Main References Consulted on November 4, 2026

| Country / Subject | Primary Source | Usage |
| --- | --- | --- |
| France | [IISR, Part 5, Cerema](https://equipementsdelaroute.cerema.fr/IMG/pdf/2025_09_03_iisr_5epartie_vc_20240315_relu_jcb_cle28888d.pdf), [EB10/EB20, Légifrance](https://www.legifrance.gouv.fr/loda/article_lc/LEGIARTI000049319411) | Name, borders, direction panels and composition-dependent dimensions. |
| Germany | [VwV-StVO](https://www.verwaltungsvorschriften-im-internet.de/bsvwvbund_26012001_S3236420014.htm), [StVO Annex 3](https://www.gesetze-im-internet.de/stvo_2013/anlage_3.html) | Ortstafel 310/311, name hierarchy and supplementary information. |
| Austria | [StVZVO, Annex 3](https://ris.bka.gv.at/eli/bgbl/ii/1998/238/ANL3/NOR40156588), [StVO §53](https://www.ris.bka.gv.at/NormDokument.wxe?Abfrage=Bundesnormen&Gesetzesnummer=10011336&Paragraf=53) | 960 × 630 mm family and adapted height. |
| Belgium | [SPW, Typography](https://securotheque.wallonie.be/equipements/signalisation-c/generalites/typographie-et-composition-du-message-sur-les-signaux-routiers), [Consolidated 1976 Decree](https://wallex.wallonie.be/eli/arrete/1976/10/11/1976101105/2024/02/19) | Capitalization and F1 family; simplified silhouette also guided by the Schilde photograph. |
| Netherlands | [CROW, Chapter H](https://kennisbank.crow.nl/public/gastgebruiker/WOBU/Verkeerstekens_%28toepassing%2C_plaatsing_en_uitvoering%29/Hoofdstuk_H._Bebouwde_kom/29513) | Blue H1 sign, place name and conditional municipal reference. |
| Poland | [Gov.pl, Sign Drawings](https://www.gov.pl/attachment/9a372081-6a9b-4843-9a39-8b38da07436d) | E-17a, 530 mm height and name-dependent width, distinction from D-42. |
| Romania | Recea photographs provided for this work | Simple white variant and narrower lettering. Dimensions selected for scenery, not presented as regulatory standards. |
| United Kingdom | [DfT, Traffic Signs Manual](https://www.gov.uk/government/publications/traffic-signs-manual), [Alphabet Working Drawings](https://www.gov.uk/government/publications/traffic-signs-working-drawings-tsrgd-2016-schedule-17) | Transport family and composition. |
| Ireland | [Department of Transport, Traffic Signs Manual](https://www.gov.ie/en/department-of-transport/publications/traffic-signs-manual/) | Distinction between language lines; no fabricated translations. |
| Sweden | [F10 Platsmärke](https://www.transportstyrelsen.se/sv/vagtrafik/trafikregler-och-vagmarken/vagmarken/lokaliseringsmarken-for-vagvisning/platsmarke/), [Tratex](https://www.transportstyrelsen.se/sv/vagtrafik/trafikregler-och-vagmarken/vagmarken/om-vagmarken/teckensnitt/) | Blue place-name sign and Vit font. |
| Norway | [Statens vegvesen, Handbook 050, Part 4B](https://vegvesen.brage.unit.no/vegvesen-xmlui/bitstream/handle/11250/189861/handbok_050_2009_Del_4B.pdf?isAllowed=y&sequence=1) | Blue 727.1 sign, with names optionally spanning multiple lines. |
| Spain | [BOE, 2025 Catalogue](https://www.boe.es/eli/es/rd/2025/06/10/465/dof/spa/pdf) | S-500 and CCRIGE alphabet. White variant with black border selected. |
| Portugal | [IMT, Usage Criteria](https://www.imt-ip.pt/wp-content/uploads/IMTT/Portugues/InfraestruturasRodoviarias/InovacaoNormalizacao/Divulgao%20Tcnica/SinalizacaoVerticalCriteriosUtilizacao.pdf) | N1a locality sign. |
| Italy | [MIT, Directive and Annex](https://www.mit.gov.it/sites/default/files/media/normativa/2016-02/Decreto_Ministeriale_protocollo_777_27-04-2006_all_1.pdf) | Built-up centre sign, distinction from municipal boundaries. |
| Switzerland | [Signalling Ordinance, Bern Cantonal Police](https://www.police.be.ch/content/dam/police/dokumente/police-be-ch/d/sicherheitsunternehmen/signalisationsverordnung-de.pdf) | Blue/white variants. |
| Denmark | [Retsinformation 425/2023](https://retsinformation.dk/eli/lta/2023/425), [426/2023](https://retsinformation.dk/eli/lta/2023/426) | E55 built-up-area family, simplified silhouette. |
| Estonia | [Riigi Teataja](https://www.riigiteataja.ee/et/dyn/103062026012/id/103032011006) | Distinction between built-up area / place name and symbol family. |
| Latvia | [Likumi, Traffic Regulations](https://m.likumi.lv/ta/id/274865-celu-satiksmes-noteikumi?hl=lv-LV), [CSDD, Illustrations](https://www.lps.lv/uploads/docs_module/10_CSDD.pdf) | Blue locality sign and crossed-out exit; not a white built-up-area sign. |
| Finland | [Finlex 379/2020](https://www.finlex.fi/en/legislation/2020/379) | Built-up-area signs kept distinct from the existing blue place-name sign. |
| Hungary | [NJT 20/1984](https://njt.jog.gov.hu/jogszabaly/1984-20-20-20) | White variant with black border. |
| Turkey | [KGM, 2015 Manual](https://www.kgm.gov.tr/SiteCollectionDocuments/KGMdocuments/Trafik/IsaretlerElKitabi/TrafikIsaretleriElKitabi2015.pdf) | B9 according to locality category. |

For the remaining entries in the matrix, a consistent scenery family is retained and adjusted. Their complete national designs have not been verified against a primary specification. Their dimensions are therefore not labelled as "official".

## Rebuild Previews and Run Tests

```sh
python tools/preview_town_signs.py build/town-previews
python tools/run_tests.py test_town_layouts test_regional_furniture test_europe_infrastructure test_regional_geotiles
```

Previews use the triangles, UVs and textures from the actual generator. They are rendered outside the game using a front-facing projection; lighting, BeamNG import, night-time rendering and readability while moving still need to be verified in-game under Windows.

The generated atlases are already included. Rebuilding them requires Pillow and fontTools, development-only dependencies:

```sh
python tools/build_town_fonts.py
```

## Integration with BeamNG.Earth Town Signs (Settings > World > Town Signs)

When the *Town signs* setting is enabled (the default), `server/townentry.py` places entrance and exit signs (municipal boundaries and built-up areas).

When the regional kit is enabled, French (and Monegasque) signs retain their existing placement but are rendered using this model: EB10/EB20 proportions from `townlayout.py`, Typoroute L1 lettering from the atlas, the exit face on the back of the same sign, and the kit's poles (`roads.kit_town_boards`).

Without the kit, the sign faces generated by `townentry.py` remain unchanged.

## Dutch Road Sign Pilot

This is a small, opt-in addition to the current development road-sign renderer. It does not include the assets, private NDW store or client-side replacement logic from the earlier Dutch signs PR. BGT and traffic lights are outside the scope of this change.

## Enable

Start the server with both `BNE_ROADSIGNS=on` and `BNE_NL_ROADSIGNS=on` in its environment.

Keep **Road signs** enabled in the game's settings. Restart the server after changing either environment variable. Both server flags default to off; enabling ordinary road signs alone does not enable the Dutch pilot.

The pilot uses road and infrastructure data already streamed by Earth:

| RVV Sign | Atlas Role | Placement Input |
| --- | --- | --- |
| B6 | `prio.give_way` | Mapped give-way infrastructure |
| B7 | `prio.stop` | Mapped stop infrastructure |
| C2 | `reg.no_entry` | An eligible wrong-way entrance to a one-way road |
| D1 | `mand.roundabout` | An approach to a detected roundabout |

The last two are inferred scenery based on existing server rules, not a survey of individual sign positions. This is not nationwide NDW coverage.

Unsupported types are excluded by an allowlist, including newly added global roles until they have been reviewed for the Netherlands. Existing signs and speed-limit signs are left untouched; there is no country-wide hide/remove operation. Consequently, the pilot does not guarantee deduplication against every other sign source or custom mod.

## Assets and Rendering

These four designs reuse the repository's existing vector drawings in `tools/build_sign_atlas.py`: `give_way`, `stop`, `no_entry` and `d_round`.

STOP lettering is drawn using strokes, without an external font. No downloaded sign face, photograph, vendor image or new per-sign model is included.

The existing `vienna_w` atlas and its metal material are shared with other countries. The atlas generator remains reproducible using:

```sh
python tools/build_sign_atlas.py
```

The RVV identifiers refer to [RVV 1990, Annex 1](https://wetten.overheid.nl/BWBR0004825/#Bijlage1).

The artwork is simplified game scenery, not certified manufacturing artwork. Existing placement dimensions are provisional game defaults and do not claim compliance with all Dutch sign-placement requirements.

The existing native server kernels place and batch all sign panels, backs and poles into the tile's single `rsigns` mesh, using two shared materials. No per-sign Lua update loop or separate DAE catalogue is added.

Existing pavement and bridge checks, elevation sampling, optional sign queue, tile unloading and settings switch remain in control. Missing map inputs result in no pilot signs being generated.

## Follow-up: Publicly Available Sign Locations

An NDW implementation should be a separate, reviewable dataset producer for BeamNG.Earth-data and its normal tile host, with a reader that uses Earth's cached tile-fetching system.

It must not require the contributor's local store or contact the George API during gameplay.

Only identifiers, RVV codes, coordinates, direction and applicable qualifiers should be exported. Vendor images and photographs must not be included in the atlas or dataset.

[NDW's general data terms](https://docs.ndw.nu/algemeen/data-gebruiksvoorwaarden/) state CC0 unless a dataset or product specifies otherwise.

Verify the terms of the specific traffic-sign export and record its provenance before publishing it; the general statement alone does not establish rights to third-party images.

Hosting and dataset publication require coordination with the data repository's maintainer. This pilot requires neither publication nor a private data folder.

## Validation

```sh
python -m unittest discover -s server/tests -p test_roadsigns.py
python tools/build_sign_atlas.py --check
```

The tests check country switches, supported roles, existing-country behaviour and shared mesh generation.

Visual in-game review of Dutch approaches is still required before considering this experimental placement complete.
