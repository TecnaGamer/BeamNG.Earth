# Speed camera data: notice

`cameras_ru.csv`: every speed camera mapped in Russia in OpenStreetMap (`highway=speed_camera` nodes), one snapshot
taken through the Overpass API on 2026-11-29 (about 03:59 UTC), 11750 cameras. Tab-separated, no header, one camera a
line: latitude, longitude, `maxspeed`, `direction` (the tags as mapped; empty where not mapped). Nothing else was
changed or added.

Taken with this Overpass query, the one the maintainer tool `tools/update_cameras.py` sends (`python3
tools/update_cameras.py RU`: run by hand, offline from the game; the main Overpass instance only, a few tries with
back-off, Retry-After honoured, the answer capped at the mod's own limits and checked before it is kept):

```text
[out:csv(::lat,::lon,maxspeed,direction;false)][timeout:300];
area["ISO3166-1"="RU"][admin_level=2]->.a;node[highway=speed_camera](area.a);out;
```

Since 2026-12-07 the tool asks for the same cameras plus an out-count record (`::count` in the CSV fields, `out count;`
after `out;`) and replaces a snapshot only when that record ends the answer and matches the number of cameras in it,
so an answer Overpass ended early is never kept. The count field is dropped before writing: the file's form is the
same. The snapshot above predates that check.

© OpenStreetMap contributors. This file is a derived database of OpenStreetMap data and is available under the Open
Database License (ODbL) 1.0: https://opendatacommons.org/licenses/odbl/1-0/. See
https://www.openstreetmap.org/copyright.

The mod reads these files offline; it requests nothing from OpenStreetMap or Overpass while playing.
