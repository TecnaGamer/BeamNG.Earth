# tq187 decisions needing the user

## A. Endpoint session (implemented: the safest option)
While Mapterhorn's archive binding is definitively absent (archives.json 404 / invalid, no bindings.json on disk),
earthd's start sets BNE_MT_ENDPOINT=on for the whole start. The live endpoint's tiles are then complete reads (no
revisit fault, so no forever-short builds), and the switch is keyed like any build switch (code_key, switches_key,
plans_switches_key), so nothing built on the endpoint is ever found under the pinned release's keys. No decoded mirror
is written, raw endpoint bytes stay memory-only, and roadz's lidar answers go to a "-ep" root. A transient failure or
offline start keeps the pinned keys (stand-ins fault as before), so a blip never moves a session's keys.
Open for the user:
1. Cost: endpoint sessions do not read the shared decision archives or BeamMP plan shares (their vkey holds
   plans_switches_key). Reading pinned archives inside an endpoint-keyed session would be safe (pinned data in an "may
   contain endpoint data" namespace) but mixes releases at seams. I kept it strict. Publishing archives.json
   (tools/build_mt_bindings.py, HOSTING.md) ends endpoint sessions at each player's next start.
2. CDN packs off (z0-12 from the endpoint) is NOT made an endpoint session: a CDN blip at start would move every key.
3. A binding that exists but lacks a newer archive still faults reads in that region (pinned session): short there.
4. Alternative rejected: "short for the first N seconds" stores endpoint data under pinned keys once N passes.
