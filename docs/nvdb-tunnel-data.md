# Norwegian tunnel data

Run the recipe from the source checkout with the current `earthfast` module
built by `python tools/build_native.py`. This example fetches a review area near
Bergen. The output directory can be anywhere outside the source checkout.

```sh
python tools/prefetch_nvdb_tunnels.py 60.3814 5.3135 --cache-dir /path/to/player/cache --output /path/to/nvdb-review
```

The script uses the existing regional border index to verify the location. It
requests [NVDB API v4](https://nvdbapiles.atlas.vegvesen.no/) types 67, 69 and 581
inside the v025 recipe's 1,250 m search radius, with geometry in EPSG:4326. The
`netfetch` host policy applies to every request. Each archive contains the raw
responses in page order. The script prints the SHA-256 of each archive for use
in review notes. NVDB maintains the live dataset, so later requests can return
updated objects. Since this split ships zero source data files, there are no
bundled-data checksums.

`BNE_NVDB_WIDTHS=on` enables separate on-demand requests for calculated paved
widths (838) and historical widths (583), using the map data cache. It applies
only to eligible road features that resolve to Norway, have no mapped width,
and match an unambiguous NVDB width along their full length. The same width is
available to the road, bridge and tunnel spec builders. Opting in selects a
separate cache namespace for plans and terrain, with a new one each fortnight,
when the surveys are asked for again. A survey that could not be read leaves the
usual widths, and nothing built that way is kept. Tunnel heights come from the
`dev` tunnel pipeline and its existing road-height source.

`BNE_NORWAY_ROCK_PORTALS=on` enables the compact bare-rock headwall on eligible
minor-road mountain tunnels in Norway. The selector uses the existing country
index and terrain fit. The native portal mesh keeps the road opening and uses
the terrain rock material for its headwall. The existing styles still apply at
low arches, underwater tubes, roads crossing over a mouth, and shallow slopes.

Both options need kernels of the native module (`NVDB_WIDTHS_ABI`,
`NORWAY_ROCK_ABI`). With a module that lacks them the server starts as usual,
says so once in its log and leaves the option off.

Inneholder data under norsk lisens for offentlige data (NLOD) tilgjengeliggjort av Statens vegvesen.
[NVDB data terms](https://www.nvdb.no/rammer-regelverk/vilkar-og-ansvar/vilkar-for-bruk-av-data/)
