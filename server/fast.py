"""The world server's Rust kernels (native/earthfast, built by tools/build_native.py).

The road tiles' hot loops were Python over tiny numpy arrays (a 2026-10-15 profile: the islands' curb ray march alone
was ~20 % of a road tile, 0.9 s of ~4 s); the compiled module does them in one call. The server needs it: the Python
twins of the kernels are gone (the user, 2026-10-21: "we dont need 2 versions of the same thing"); require() says
what is missing when it cannot be loaded.
"""
import os
import sys
from functools import cache

# Keep NumPy local to the array adapters. CPU placement needs require() before BLAS starts.
try:
    import earthfast as _ef
except ImportError as e:    # no binary for this platform / Python: require() says so, with this reason
    _ef, _IMPORT_ERROR = None, str(e)
else:
    _IMPORT_ERROR = None

AVAILABLE = _ef is not None

# --- the exit: no thread on top of the kernels' Rust frames while the interpreter finalizes -------------------------
# CPython before 3.14 (the packaged app's 3.12) ends every other thread that takes the GIL during finalization with
# pthread_exit(), on Linux a forced unwind through all the thread's frames. A background thread in a kernel then (the
# de-shadow worker's horizon march, an imagery fetch thread's decode, Python that a kernel had called back) was unwound
# through Rust frames: undefined behaviour that crashed (SIGSEGV in the final garbage collection) or hung the process at
# exit (2026-11-24, test_deshadow under 3.12; earthd and its pool processes exit the same way). The vendored PyO3's
# exit_guard (earthfast 622, begin_exit) parks those threads instead, as 3.14 does itself. Registered at the module's
# first import: atexit runs its hooks last-in first-out, so every hook registered after this one (protocol's host
# shutdown, the caches' closes) runs before it, with the threads still free to finish what they wait for. The analyses'
# pacing and dem.sample's fetches run between native calls since 742, with no Rust frame under them; other kernels still
# call Python (blockgrid, geo_frame, polardem).
EXIT_WAIT_S = 3.0       # at most this long for the threads in Python on top of a kernel (polardem's read)


def _exit_hook():
    try:
        import pacer
    except ModuleNotFoundError as exc:
        if exc.name != "pacer":
            raise
        # The client-mod build ships no pacing workers. Still enter the native exit guard.
    else:
        pacer.exiting(EXIT_WAIT_S)      # wake the sleepers before their kernels park
    if getattr(_ef, "VERSION", 0) >= 622:
        _ef.begin_exit(EXIT_WAIT_S)


if _ef is not None and sys.version_info < (3, 14):
    import atexit
    atexit.register(_exit_hook)
# 674: season_grade_core keeps smooth winter grass in its source colour (PR 1563; WINTER_GRADE_REV 2 in season_key).
# 675: deck_pieces partitions the finished bridge deck into collision-only parts.
# 676: meshtrim deck_overlay_clamp (675 is deck_pieces).
# 677: deterministic carriageway solver (iteration cap, diagnostics; carriageway_profiles returns None when it fails).
# 678: class12-based Mapterhorn ground filtering (demtiles.rs).
# 679: snowpack.rs (the planet snow pack format: decode, replay, canonical encoder; the offline snowground_build tools use it, the server does not call it, so MIN_VERSION stays 678).
# 681 (680 is claimed by radio-s13a-impl): snowpack.rs SnowShard.point / road_levels, saved-state caps, snowpack_sample(h0) for server/snowpack.py (W5 J5, off until cdn.json names a snow pack; snowpack.py requires 681, MIN_VERSION stays 678).
# 685 (682, 683 claimed elsewhere; 684 by tq230): roadsys prof.rs QP_FORMAT 8, the crossing floor over the crossed face (BNE_ROADSYS heights / surface only: roadsys.HEIGHTS_KERNEL / SURFACE_KERNEL require it, MIN_VERSION stays 678).
# 686: roadsys prof.rs QP_FORMAT 9, the face floors at matching points of the two roads (BNE_ROADSYS heights / surface only, as 685).
# 687: roadsys_end_digs (square.rs dig_w / dig_at, tq240 S1: a low's dig is its own, a deck end's abutment ground the dug one; BNE_ROADSYS heights / surface only, MIN_VERSION stays 678).
# 688: roadsys square.rs SqStroke.keep (SQ_FORMAT 3): a deck end at a tunnel's mouth keeps the plans' ground round it where a low digs (tq240; BNE_ROADSYS heights / surface only, MIN_VERSION stays 678).
# 689: roadsys square.rs keep_ends (SQ_FORMAT 4: deck ends at their own tunnel's mouth or a deck-tunnel joint keep their ground; dig_w = max(kept base dig, record mouth dig)), roadsys_pins_legacy takes kw, roadsys_end_digs removed (unused since 688) (tq240 Codex r240c; BNE_ROADSYS heights / surface only, MIN_VERSION stays 678).
# 690 (tq252; roads-worse-fix holds 689: whichever lands second renumbers): roadsys prof.rs QP_FORMAT 10, no dig credited at a deck's landing (landing_dig, R1) (BNE_ROADSYS heights / surface only, MIN_VERSION stays 678).
# 694 (tq255, Codex r252r; roads-worse-fix holds 693 / BNE_ROADSYS 14 / SQ_FORMAT 5: the branch landing second renumbers above the other's): roadsys prof.rs QP_FORMAT 11 (the landing's knot bounds whatever the centre's credit) (BNE_ROADSYS heights / surface only, MIN_VERSION stays 678).
# (tq259 r15, Codex r259m: R2's profile_pin_field(qtaper=) and square.rs' face-edge holds cut, deleted from the source: no server code asks for qtaper; 694 still names QP_FORMAT 11 and R1.)
# 695 (tq259 Codex r238c / d259, THE CUT): roadsys square.rs SQ_FORMAT 7 (each run end's owner tunnel end in the record, rule P's moved portal shelved, the stub rule in tunnel.rs, legacy one question per tunnel range, KEEP_ARMS_MAX 16 in resolve_joint and both case readers, floors in the key); roadsys_tunnel_mouths a 10-tuple (tunnelrec.KERNEL 695). BNE_ROADSYS heights / surface / tunnels only, MIN_VERSION stays 678. roads-general-rule renumbers above this (696).
# 694 (tq257 Codex r238b #1-#4): roadsys square.rs SQ_FORMAT 6: one pairing rule at a node (resolve_joint: an arm's active mouth chosen by the legacy flags first, then one maximum matching of deck arms to mouth arms, first by rank), the keep problem stored per stroke (kcases) and one legacy question per tunnel end (tq); tunnel_lines and roadsys_pins_legacy take the questions' flags and an opaque case blob (BNE_ROADSYS heights / surface only, MIN_VERSION stays 678). roads-general-rule renumbers above this (695). (r238b #4: a crossing low over a tunnel range goes with its nearer end: PinTun dx, dropped when that end is flagged legacy)
# 693 (tq255 Codex r238a #3): roadsys square.rs SQ_FORMAT 5: the record's mouths (mlows) apart from the crossing lows; each keep entry tagged with its tunnel (built mouth, mapped mouth, fixed), tunnel_lines' keep groups and roadsys_pins_legacy's kws / kbuilt / klegacy: a tunnel flagged legacy takes its mapped mouth's keep, not the record's (BNE_ROADSYS heights / surface only, MIN_VERSION stays 678).
# 692 (tq255 Codex r238a; 690 roads-general-rule, 691 waterfloor): roadsys square.rs keep_ends pairs one deck arm with one tunnel arm per joint (direction, one-way flow), a ground road keeps only handing over to that deck; tunnel_goes_on (record and mapped fallback): a side tunnel no longer hides a portal; loops read per end (BNE_ROADSYS heights / surface only, MIN_VERSION stays 678).
# 697 (tq265 friday merge): roadsys roads-general-rule's 694 (prof.rs QP_FORMAT 11) + roads-worse-fix's 695 (square.rs SQ_FORMAT 7, POOL) in one native with winter-dev-races' 696; the BNE_ROADSYS guards HEIGHTS_KERNEL / SURFACE_KERNEL / POOL_KERNEL are all 697 (KernelFloorTest: the newest roadsys line here). VERSION and MIN_VERSION are 698 since the native rebuild (next line); this line stays 697.
# 698 (friday merge): winter's far slot leases renumbered above the roads' 697 (lib.rs VERSION and MIN_VERSION 698; FAR_LEASE_ABI stays 1).
# 699 (tq340): roadtone.rs green_cast (surface.PHOTO_ROAD_TONE's 10th column: paved and concrete tones held to a green-cast margin); PaintStyle and paint_*_toned take 10-column rows.
# 700 (tq384 stage 0): jobtrace.rs, the opt-in job trace (jobtrace_open / emit / key / digest / frame_* / wait / flush / stats / host; JOBTRACE_ABI 1, server/jobtrace.py checks both). MIN_VERSION 700: the Python names the interface (the rule), even with the trace off.
# 702 (tq334): demledger.rs, the session answer ledger (dem_ledger_start / ask / stats / stop / hmac; DEM_LEDGER_ABI 1, server/demledger.py checks both): a loopback listener on Rust threads in the process that minted the endpoint token. 701 is left to #1588 (airports); renumber at merge if needed.
# 702 (tq1545 slice B, PR #1545): species.rs, vegetation's species rules (species_groups / conifer_share / conifer_odds / veteran_oaks / open_groups / coast_palms; SPECIES_ABI 1, checked at start by require_far_lease), in the same 702 rebuild as tq334's dem_ledger_* (701 is left to #1588); the branch merging second keeps one 702 line and joins the notes.
# 703 (tq567 / tq557, the isolation release): decslice.rs / decslice_core.rs, the decision digests in Rust (dec_canonical / dec_ring / dec_slice_digest / dec_dep_digest / dec_node_index, tq567) and dec_ways_record / dec_ways_parse / dec_merge with DEC_SLICE_RULE (tq557; decisions.SLICE_NATIVE 703 names them). MIN_VERSION 703: the highest number a server call requires (the rule: MIN_VERSION = the highest the server needs).
MIN_VERSION = 753 # (753: bridges past an underpass and bridges that go on at a junction (PR #2573), note below; 752: the seventh tunnel batch (PR #2578), note below; 751: the imported bridges' approaches, the mapped trees' species and four more settings, note below; 750: lake ice (snowice.rs; SnowLook with S1 tables of 8 columns, SNOWLOOK_ABI 4), note below; 748: the sixth tunnel batch and the ramps' lanes at a bridge's end (PRs #2536 and #2543), note below; 747: the geotiles' owners and nearby search, the local road weather's plans and the hourly snow records (PRs #2523 to #2527 and #2530 to #2532), note below; 746: the traffic models, the offline worker, the late ground and the terrain grids (PRs #2509 to #2512, #2515, #2516, #2518, #2519, #2521 and #2522), note below; 745: the fifth tunnel batch (PR #2389), TUNNEL_SHAPE_ABI 2; 744:the background imagery, the terrain texture borders and skirts and the rock faces (PRs #2482, #2485, #2486 and #2487), WARM_POLICY_ABI, TEXTURE_GUTTER_ABI, SKIRT_UV_ABI and ROCK_MASK_ABI 1; 743: the private cliff assets, the provisional terrain and the deadline scheduler wait in Python (PRs #2434, #2436 and #2437), STOCK_ASSETS_ABI 2, PROVISIONAL_ABI 1 and SCHED_ABI 1; the far field's restore, deltas, horizon and pump (PRs #2438, #2441, #2442, #2447 and #2448), FAR_RESTORE_ABI, FAR_DELTA_ABI, FAR_SIGHT_ABI and FAR_PUMP_ABI 1; the bridge decks for the mod (PRs #2449, #2450 and #2452), BRIDGE_LANE_ABI, DECK_SPANS_ABI and BRIDGE_STEPS_ABI 1, note below; 742: the highway signs' ports (PRs #2411 to #2419), the terrain shadow fit, the colour filters and the elevation sampler without callbacks (PRs #2422, #2424 and #2426) and the terrain block's rows (PR #1967), note below; 739: the outside contributors' batch and five ports (PR #2402), each new kernel with its own ABI constant, and the launcher's APP_LINUX_QUESTION_ABI 2, LAUNCH_CONSOLE_ABI 2, LAUNCH_DESKTOP_ABI 2, and the eight PRs #2403 to #2410 (NAV_PROFILE_ABI, RANDOM_ROAD_ABI, PLANT_STREAM_ABI, START_PLACE_ABI 2, SHIELD_SPACING_ABI); 738: the launcher and add-on ports (PRs #2384 to #2388 and #2390 to #2393), each with its own ABI constant; 737: the Rust waves 6 to 10 (PR #2381), each new kernel with its own ABI constant; 736: never shipped (PR #2389 waits); with PRs #2380, #2396 and #2397; 735: the lanes through roads (PR #2373): underpass_offsets' hold, pins and eighth setting, width_rejected's ramps, other heights of gradebins and approach_add, UNDERPASS_ABI 2, WIDTH_REJECTED_ABI 2; with tq 781, the launcher's shader store stamp; 734: PR #2224, parts of the kernels in files of their own that the Rust world server reads too, the same results and no new call; 729: the bridge landing, 2026-12-29: the bridge supports' lines_near_box / clear_of_lines / pier_obstacles, BRIDGE_SUPPORTS_ABI 1 (PR #2319), and the eighth bridge batch, BRIDGE_ENDS_ABI 2, RAIL_DECKS_ABI 1; 728: the fourth tunnel batch, 2026-12-29 (727 was never released): tunnel_sill, deck_tube_room, tunnel_level_joined, and tunnel_sections_buried / tunnel_chain_nodes with other floors, TUNNEL_SHAPE_ABI 1 (PR #2313); 726: the joined lanes of 2026-12-29 with wave 3: osm_own_way_lanes, snap_junctions' oneway, AUTOBAHN_LANE_M 3.7 (PRs #2309, #2310); 718: Rust wave 3, note below; 717: the lanes of 2026-12-28 together, note below; 716: 711 and 712 together, 2026-12-28; 712: the winter road kernels' new results; 711: the reviewed branches of 2026-12-27 together, note below; 710: three faults of the road train's pictures, 2026-12-27, note below; 709: the road train's drives, 2026-12-27; 708: the road train, 2026-12-26; 704: rail_seg_hits, read by every railway beside a road; 703: tq567 decision digests and tq557 dec_ways_* / dec_merge / DEC_SLICE_RULE, the isolation release; 702: species.rs (#1545) with tq334's dem_ledger_*; 700: jobtrace_*, the opt-in job trace (BNGE_JOBTRACE), tq384 stage 0; 699: roadtone green_cast, tq340; 698: winter's far slot leases renumbered above the roads' 697 at the friday merge; 696: the far slot leases, farowner.py: restore_batches publish callable, restore_publish / restore_finished by lease, start_renewal through Server._far_admit, also identified by name: FAR_LEASE_ABI, require_far_lease (682 was first used here, but pr1588-fix numbered its airport kernels 682 too, and 683-695 are taken on other branches); 678: 673: the deck seat r5 kernels on dev's 672 local road state; 672: roadstate.rs, the local road state L1 (was 665); 671: roadsys_end_groups, the deck seat round 5 hand-over end groups; 670: the deck seat kernels (seat_plan / zone_tops, wire_assembly_cull, the roadsys_reads feature selector, roadsys_decks skew_query and roadsys_ceil_covered_box); 669: the tunnel kernels (654, 659, 667 on their branch, then 668 there: shared tube walls and shoulders, flush mouth terrain, crossing-constrained portal hoods, t1k round 4's shell cuts at diverging lanes) on dev's 668; 668: Earth Radio database and tuner; 664: the road paint-list decode, roads.regional_unpaved / merged_surface / osm_surface_column / _regional_rows, mapgeom.RuleTable.rows rule_row_index, roads._cell_ranges range_snapshot / range_todo, roadlayercache.decode road_cache_items, gradesep._layer_rows gradesep_styles (Codex port 9); 663: powerplants.rs, the power plants' index, kit and tower shells, the host's plant tracker; 662: rail_profile's TUNNEL_NEED_M (rail tunnels under the ground) and FarState.forget_shown (far tiles the mod never had, sent again); 656: snow.rs road water film and evaporation, black ice from a thin film, grip pass 2 (was 642); 655: snowobs / snowfield, local weather S1 (was 645); 652: paintpar.rs, the ground photos' tone paint on several threads and paint_step_ms; 651: the terrain block's elementwise kernels threaded, the same bits; 650: the GPU service, gpu_info / gpu_last / gpu_stats / gpu_allowed, and RGBA integer mips for bc7.mips; 649: roadsys_kept_ends / approach_run / ramp_dz and embank_lift / along, M5 round 8 (first numbered 643); 647: airtraffic adsb_compact / adsbdb_route, the live air traffic; 648: phenology leaf_calendar, the trees' leaf cycle, and texdds' coverage derive; 644: snow_band_table_relief, the snow bands cut to the cell's relief; 641: roadwear puddle_spots, the aquaplaning's puddles; 640: winter W3, snowroad.rs and SnowLook's 15 road slots; 639: roadwear puddle_plan) the newest kernel signature the server calls (earthd checks it at start) ...
# 704 (outside-train-1222): rail_seg_hits (PR #1718, server/railways.py requires it) and the nvdb99_* kernels (PR #1621, only with BNE_NVDB_MARKINGS=on: nvdb_markings.NATIVE), and sidewalk_mesh2 kind 2 (PR #1614, only with BNE_MAPPED_FOOTPATHS=on); MIN_VERSION 704 (rail_seg_hits is a default call).
# 708 (the road train, 2026-12-26: PRs #2206, #2203, #2141, #2200, #2201, #2166; 705 and 707 are claimed by #1588 and #1565): roadsys prof.rs QP_FORMAT 15 and square.rs SQ_FORMAT 12 (HEIGHTS_KERNEL / SURFACE_KERNEL / POOL_KERNEL 708), the tunnel kernels' changed arguments, deck_trim_overlaps' eighth value, deck_follow_held, abut_between, bank_top and the lane kernels. Their branches kept 703, so a module without them passed; MIN_VERSION 708 refuses it.
# 709 (the road train's drives, 2026-12-27): roadsys net.rs Stroke.outer / Stroke.hang, ceil.rs at a tunnel's mouth, square.rs SQ_FORMAT 13, product.rs PIECE_FORMAT 3 (HEIGHTS_KERNEL / SURFACE_KERNEL / POOL_KERNEL 709, CEIL_KERNEL 709): the same calls, other rows; MIN_VERSION 709 refuses the unreleased 708 module.
# 710 (three faults of the road train's pictures, 2026-12-27): roadsys endmatch.rs lifts_held (a deck end's lift fades out in its own part), tunnelmouth.rs in_width (a street over the lid no longer holds a mouth up whose cut is the portal's own sample alone), levelrules.rs Prm.end_node (roads.END_NODE_M, a parameter an older module ignores without an error), tunnelapproach.rs tunnel_approach_blends (a short approach's easing said once, tunnel_approach_apply's blends): HEIGHTS_KERNEL / SURFACE_KERNEL / POOL_KERNEL / CEIL_KERNEL 710, SQ_FORMAT 13 and PIECE_FORMAT 3 as they were; MIN_VERSION 710 refuses the unreleased 709 module.
# 711 (the reviewed branches of 2026-12-27 together): roadsys prof.rs QP_FORMAT 16 and square.rs SQ_FORMAT 14 (HEIGHTS_KERNEL / SURFACE_KERNEL / POOL_KERNEL / CEIL_KERNEL 711); new kernels: tunnel_portal_arms / tunnel_first_metres / tunnel_portal_room / tunnel_approach_walks, girder_tops, survey_older / survey_older_at, model_silhouette / model_fit_* / model_own_outline / model_cover / osm_join_ways, deck_ground_cover, underpass_in_open, station_track_ground / station_slab_foot, rail_bridge_ends, bus_wall_run, pitch_*, bdtopo_unmatched, hedge_items, foot_landing_points / foot_landing (LATE_KERNELS), and rust1's ports (cg_*, ci_*, feed_*, geo_*, gravity_*, mf_*, mi_*, ot_*, pages_*, pd_*, rt_*, wp_* and the other modules with an interface number of their own); other arguments or answers: tunnel_mouth_ramps (deep, fork, walked), RoadRules.structure_widths (deck, and the deck_room column), rail_pier_obstacles, rail_tile_mesh, gen_ground, the terrain packs, texture batches and the hole filling. MIN_VERSION 711 refuses every 710 module, one of a single branch too.
# 712 (tq712; 705-711 are taken): the winter road kernels' results (snow.rs, snowpack.rs, roadstate.rs) changed under 704, no new interface (snow / roadstate / snowpack.NATIVE stay): MIN_VERSION 712 so that an older 704 module, with the old results, is refused.
# 716 (2026-12-28): the modules of 711 and 712 in one build, and the solid rails of #2255 (RAIL_DRIVE, railmesh/drive.rs; crossing_posts
# tells each device's tracks): MIN_VERSION 716, so that neither of the two alone passes
# 729 (the bridge landing, 2026-12-29): roadsys prof.rs QP_FORMAT 18 and square.rs SQ_FORMAT 15 (the ends, piers and gaps of
# PR #2337's batch; HEIGHTS_KERNEL / SURFACE_KERNEL / CEIL_KERNEL / POOL_KERNEL), BRIDGE_ENDS_ABI 2, RAIL_DECKS_ABI 1; the
# bridge supports' lines_near_box / clear_of_lines / pier_obstacles, BRIDGE_SUPPORTS_ABI 1 (PR #2319).
# 740 (the ninth bridge batch, 2026-12-30, shipped with 742): roadsys nosefill.rs and deck.rs, the gap where two decks part (BNE_ROADSYS 34;
# QP_FORMAT 18 and SQ_FORMAT 15 stay; HEIGHTS_KERNEL / SURFACE_KERNEL / CEIL_KERNEL / POOL_KERNEL 740), planends.rs'
# bridge_forks and bridge_span_beside (BRIDGE_ENDS_ABI 3), bridgepiers.rs' bridge_pier_columns (BRIDGE_SUPPORTS_ABI 2).
# 742: the highway signs' ports (PRs #2411 to #2419), each checked by name where it is called: ROUTE_STATIONS_ABI,
# HIGHWAY_ROUTES_ABI, SIGN_GEOMETRY_ABI, GANTRY_ABI, SIGN_LAYOUT_ABI, GUIDE_MESH_ABI, GUIDE_INK_ABI, ROUTE_MARKER_ABI,
# SIGN_PAVEMENT_ABI (all 1); the terrain shadow fit (PR #2422), SHADOW_BATCH_ABI 1: ShadowMarch, SunRow and sun_* in place of
# shadow_horizon and sun_scores, which called pacer.pace from Rust; the colour filters (PR #2424), COLOUR_BATCH_ABI 1:
# ColourBlur, ColourRatio and SeamComponents in place of colour_blur and colour_ratio, seam_components without its pace
# argument; the elevation sampler (PR #2426), DEM_SAMPLE_ABI 1: dem_begin and its state in place of the native dem_sample
# (fast.dem_sample answers its requests); and the terrain block's rows written in place (from PR #1967; no new call, the
# same results). The launcher's waits (PRs #2428 and #2429) loop in Python, one native call per step: GAME_LIFECYCLE_ABI 2,
# LAUNCH_MONITOR_ABI 2, STEAM_ECHO_ABI 2 and SHADER_STAMP_ABI 4. The session
# pins and the manifest files (PR #2430) wait and write in Python: MANIFEST_ABI 2 and SESSION_PINS_ABI 2.
# The baked packs' and the turbine index's files (PRs #2431 and #2433) are listed, locked, read and written in
# Python: BAKE_PACK_ABI 3 and WIND_TURBINE_ABI 3.
# 746: ambientstock.py: VEHICLE_PARTS_ABI 1 (PR #2509), TRAFFIC_DAE_ABI 1 (PR #2510), TRAFFIC_JBEAM_ABI 1 (PR #2511),
# TRAFFIC_OFFSETS_ABI 1 (PR #2512) and TRAFFIC_ARRAY_ABI 1 (PR #2515); jobworker.py: JOB_REQUEST_ABI 1 (PR #2516) and
# WORKER_INIT_ABI 1 (PR #2521); lateground.py: LATE_AREA_ABI 1 (PR #2518) and LATE_CHANGE_ABI 1 (PR #2519); heightmap.py and
# farfield.py: TERRAIN_GRID_ABI 1 (PR #2522).
# 747: geotiles.py: GEO_OWNERSHIP_ABI 1 (PR #2523) and TILE_SEARCH_ABI 1 (PR #2524); roadstate.py: ROAD_DISPLAY_ABI 1 (PR #2525),
# ROAD_SITES_ABI 1 (PR #2526), ROAD_LEVELS_ABI 1 (PR #2527), ROAD_REVISION_ABI 1 (PR #2531) and ROAD_DELIVERY_ABI 1 (PR #2532);
# snow.py: ROAD_FORCING_ABI 1 (PR #2530).
# 747 also holds roadsys prof.rs and square.rs, one height for a bridge and its ramps (PR #2540: BNE_ROADSYS 36, QP_FORMAT 19,
# SQ_FORMAT 16; the four roadsys guards ask for it, an older module would give the old heights without a word).
# 748: roadsys handover.rs, no slot in a ramp's lane at a bridge's end (PR #2543: BNE_ROADSYS 37, QP_FORMAT 19 and SQ_FORMAT 16
# stay; all roadsys guards ask for it, STRUCTURES_KERNEL too: an older module would keep the slot without a word); the sixth
# tunnel batch (PR #2536): tunnel_end_lids and the tunnel kernels' other arguments and results.
# 745: roads.py, roadmesh.py and grading.py: the fifth tunnel batch (PR #2389), TUNNEL_SHAPE_ABI 2 (ROAD_ABIS). PR #2503's
# shared level rules have no new name. farcliffs.py, cliffcolors.py: CLIFF_WEIGHT_ABI 2 and CLIFF_TONE_ABI 2, new arguments
# (later commits of PRs #2497 and #2502); farcliffs.py: CLIFF_JOIN_ABI 1 (PR #2504); ambientstock.py: AMBIENT_MESH_ABI 1 (PR #2508).
# 744: imagery.py: WARM_POLICY_ABI 1 (PR #2482) and TEXTURE_GUTTER_ABI 1 (PR #2485); farfield.py: SKIRT_UV_ABI 1 (PR #2486);
# sheerrock.py: ROCK_MASK_ABI 1 (PR #2487), WALL_FIELD_ABI 2 (PR #2490), ROCK_UV_ABI 2 (PR #2491), ROCK_GRID_ABI 1 (PR #2494),
# ROCK_RIDGE_ABI 1 (PR #2495) and ROCK_BANDS_ABI 1 (PR #2496); farcliffs.py: CLIFF_WEIGHT_ABI 1 (PR #2497), CLIFF_PROJECT_ABI 1 (PR #2500)
# and CLIFF_TONE_ABI 1 (PR #2502); FACE_AXIS_ABI 1
# (PR #2492). The road rules of PRs #2483, #2488 and #2498 have no new name.
# 743: three more waits moved out from under a Rust frame: the private cliff assets (PR #2434), STOCK_ASSETS_ABI 2, stock_*
# in place of stock_prepare (cliffstock.py opens and reads the archives); the provisional terrain and the shared photo (PR
# #2436), PROVISIONAL_ABI 1 (earthd.py waits, provisional.rs decides); the deadline scheduler (PR #2437, only with
# BNE_V2_HOST=on), SCHED_ABI 1: SchedCore, with v2host.py's Sched and Lane in place of the native ones. The far field:
# FAR_RESTORE_ABI 1 (PR #2438: farrestore.py waits and reads, FarRestorePlan decides), FAR_DELTA_ABI 1 (PR #2441:
# far_group_deltas_f32), FAR_SIGHT_ABI 1 (PR #2442: far_horizon_distance, _extent and _radius), FAR_PUMP_ABI 1 (PR #2447:
# earthd.py's _pump_far is FarState.pump); PRs #2448 and #2446 (cut_ground, the same bytes) have no new name; farpvs.py:
# FAR_SIZING_ABI 1 (PR #2456: far_pvs_region_top) and FAR_CAMERA_ABI 1 (PR #2457: far_pvs_region, far_pvs_class, far_pvs_ppr),
# FAR_RAYS_ABI 1 (PR #2455: far_pvs_misses); imagery.py: PHOTO_BUDGET_ABI 1 (PR #2459: photo_ground_res, photo_zoom_for,
# photo_request, photo_pixels); earthd.py: TILE_VOTES_ABI 1 (PR #2476: TileVotes); posehost.py: POSE_FLOW_ABI 1 (PR #2454: pose_motion and its siblings).
# The mod's bridge decks (deckspans.py):
# BRIDGE_STEPS_ABI 1 (PR #2452), DECK_SPANS_ABI 1 (PR #2450) and BRIDGE_LANE_ABI 1 (PR #2449).
# earthd.py: MAP_SCREEN_ABI 1 (PR #2478), FAR_REVEAL_ABI 1 (PR #2479), FAR_COLLECT_ABI 1 (PR #2480), FAR_JOBS_ABI 1 (PR #2481).
# 717 (the lanes of 2026-12-28 together; none of their own numbers was released): roadsys prof.rs QP_FORMAT 17 (PR #2137: no road dug under the sea; HEIGHTS_KERNEL / SURFACE_KERNEL / POOL_KERNEL / CEIL_KERNEL 717, BNE_ROADSYS 28); survey_relief (relief.rs, SURVEY_RELIEF_ABI 1, earthd.survey_q) and demsample.rs' kept buffers (the same samples);
# ... 713 (PRs #2272-#2279): frontage_refine, line_thin, line_thin_xy, seg_dists, ring_area2 (their Python is gone), loop_crossed_any and over_tunnels (openclear.rs), and without a new call deckground.rs' and segment_crossings' boxes, countrymap.rs' run boxes, islands.rs' way home, restore_tiles.rs' photo digest;
# ... 714 (Rust wave 2): Python to Rust ports with the same results, each with its own ABI constant: driveinputs.rs
# (df_*, #2163), markrules.rs (mk_*, #2165), wearplan.rs (rw_*, #2168), bakepack.rs (bp_*, #2170), runwaymarks.rs (#2211),
# busbays.rs (#2216), busground.rs (#2218), farowner.rs / rock_inputs.rs / slot_place (#2219: the top-level rock and
# staging_link are gone), threedshape.rs / threedyaw.rs (#2220), mpwire.rs (#2169), mpshare.rs (#2158), sharehelper.rs (#2159); farowner.rs has the snow
# generation of a restore's lease too.
# 718 (Rust wave 3; 715 on its branch, never released): life_* (LIFETIME_ABI, PR #2148: the launcher's parent guard and
# bounded stop), install_begin / install_apply / profile_* / reload_* (INSTALL_FLOW_ABI, PROFILE_ENABLE_ABI,
# PROFILE_MSG_ABI, PROFILE_PREFS_ABI, RELOAD_FILES_ABI, RELOAD_PIPE_ABI, PR #2140), pk_* (PARK_PLAN_ABI, PR #2167: the
# parking plans); PR #2127 only moves the flattening, level tag and lane flow kernels (the same answers; l0_flatten
# refuses a NaN rank).
# 726 also holds Rust wave 4 (718 on its branch, never released; each kernel with its own ABI constant): PR #2123 (routing:
# route_*, directions, geocoder ranking and providers, geopoint, ground ahead, 3D map labels, place names and candidates,
# the modding API's places) and PR #2134 (the launcher's policy: paths, game folder, Steam options / runtime / launch,
# choice, crash, console, GPU and monitor rules, localization, server options, experiments, restart rules, privacy region,
# level start place, child environment).
# 726 also holds Rust wave 5 (703 and 718 on its branches, never released; each kernel with its own ABI constant): PR #2122
# (texture install, stock assets, installer discovery), PR #2124 (memory profiles, memory watchdog, CPU placement and
# detection, worker sizing, map destination requests, road prefetch order; its PreloadQueue is not used, preload.py keeps
# the queue and calls preload_far / preload_same), PR #2133 (host streams, world dispatch and hello, session sweep, terrain
# file leases, profiler, road settings; its traffic_visuals is not used) and PR #2135 (folder lookup, server profile, source
# start, add-on registry, radio, live graphics).
# PR #2128 (Rust wave 7; its number is chosen when the module is rebuilt, 703 and 716 on its branch say nothing here): the
# road tiles' map requests (ROAD_NEEDS_ABI), the road layer and layout caches (ROAD_LAYER_IO_ABI, ROAD_LAYOUT_ABI), the level
# ranges between cells and their parts (ROAD_MAP_RANGES_ABI, ROAD_INTERVALS_ABI), tunnel portals clear of the roads over them
# (PORTAL_CLEAR_ABI), the bridge chains, fit, overlaps, stacks, paths, branches, curves and easing (BRIDGE_CHAIN_ABI,
# DECK_FIT_ABI, DECK_OVERLAP_ABI, DECK_STACKS_ABI, DECK_PATH_ABI, DECK_BRANCHES_ABI, DECK_CURVE_ABI, DECK_EASING_ABI) and the
# sea tiles' low roads (LOW_ROADS_ABI): the same results, their Python is gone, each checked by name at its first use.
# 750 (tq728, lake ice; 713, 733, 743 and 790 on its branch, never released):
# snowice.rs (snowfield.ICE_NATIVE) and SnowLook with S1 tables of 8 columns (snowcover.LOOK_NATIVE; an older module takes 6),
# far_global_size (earthd.global_edge), SNOWLOOK_ABI 4. The roadsys kernels stay at their formats and floors.
# 751: model_bridge_approach (modelbridge.rs, port of PR #1615; MODEL_BRIDGE_ABI 1, in ROAD_ABIS), natural_tree_info with the
# species before the genus (from PR #1608; natural.NATIVE, natural.VERSION 2) and the experimental settings' rule() with
# BNE_NODE_MARKINGS, BNE_ROAD_ENDS, BNE_CALMING and BNE_3DMR_LOD (experimental._rules). No roadsys kernel changed.
# 752: roads.py, roadmesh.py and grading.py: the seventh tunnel batch (PR #2578), TUNNEL_SHAPE_ABI 3 (ROAD_ABIS):
# tunnel_open_beside_streets and tunnel_joint_cover, other arguments and results of tunnel_clear_lanes, other level ranges
# (a tunnel that goes on in the next cell) and grading at mouths. No roadsys kernel changed: their guards stay 748, QP_FORMAT 19
# and SQ_FORMAT 16 (BNE_ROADSYS 38 is the tunnels' alone).
# 753: roads.py: TUNNEL_SHAPE_ABI 4 (ROAD_ABIS): the same calls, other level ranges: a bridge that the map ends over an underpass
# goes on past it (levelrules past_tunnels, off in 752).
# 753 also holds roadsys deck.rs, net.rs and prof.rs (PR #2573: BNE_ROADSYS 39, QP_FORMAT 20, SQ_FORMAT 17; HEIGHTS_KERNEL /
# SURFACE_KERNEL / CEIL_KERNEL / POOL_KERNEL 753, STRUCTURES_KERNEL stays 748): the same calls, other heights.
if os.environ.get("BNE_BATTER", "off") == "vanilla":
    # ... with the vanilla slopes on (grading.BATTER_ON: batter_apply_vw, 503) too: never below the default (it was
    # set to 503 outright, which let a 505 binary start in that mode and fail at the first sidewalk, Codex r2a18)
    MIN_VERSION = max(MIN_VERSION, 531)     # (522: batter.rs cap_loosen; 531: its explicit continuation links)


class NativeMissing(RuntimeError):
    """The server's Rust module (native/earthfast) is missing or older than a kernel needs."""


# The exact rebuild (tools/build_native.py: the module for this platform from this checkout's native/earthfast; on Linux
# a release build needs zig on PATH for the glibc 2.35 ceiling, --fast a local-only one that is never shipped).
REBUILD = ("rebuild it from this source with python3 tools/build_native.py (Linux: zig on PATH, or --fast for a "
           "local-only build), or reinstall the release (its Python and native module are built together)")


def _loaded():
    """'; loaded: <the module file>' (which earthfast was imported: a stale copy beside the server shows here)."""
    where = getattr(_ef, "__file__", None) if _ef is not None else None
    return f"; loaded: {where}" if where else ""


def require(version, what):
    """Raise NativeMissing unless the module is loaded at VERSION >= version (what: the kernel, for the message). The
    kernels that have no Python twin any more (the user, 2026-10-21: "we dont need 2 versions of the same thing")."""
    have = getattr(_ef, "VERSION", 0) if _ef is not None else None
    if have is None:
        raise NativeMissing(f"{what} needs the server's native module (earthfast), which could not be loaded "
                            f"({_IMPORT_ERROR}): {REBUILD}")
    if have < version:
        raise NativeMissing(f"{what} needs the server's native module (earthfast) version {version} or newer, "
                            f"version {have} was: {REBUILD}{_loaded()}")

    if version >= 673 and (not callable(getattr(_ef, "road_swap_snapshot", None))
                           or getattr(_ef, "ROAD_SWAP_SNAPSHOT_VERSION", 0) < 2):
        raise NativeMissing(f"{what} needs road_swap_snapshot in earthfast {version}. Rebuild the native module.")


FAR_LEASE_ABI = 1       # farowner.FAR_LEASE_ABI: the far slot leases' native interface, by name (not the counter)
SNOWLOOK_ABI = 4        # snowlook.rs' SnowLook by name: the lake ice branch built more than one module numbered 713
SPECIES_ABI = 1         # species.rs' interface by name: 702 alone cannot tell a binary with the species kernels from one
                        # without (tq334's ledger is 702 too; F2 of PR #1545's review)
LATE_KERNELS = ("foot_landing_points", "foot_landing")   # kernels a module of MIN_VERSION may lack, by name
                        # (footlanding.rs, PR #1605: the road train's 710 has none, 711 does; droppable once 711 is built)


_MODEL_SHAPE_CALLS = (
    "_wedge_mask",
    "_support_z", "rotate_xz",
)


def model_shape_api(host=None):
    """Require a complete model geometry kernel before starting the world server."""
    require(MIN_VERSION, "model geometry")
    api = getattr(_ef, "threedshape", None)
    revision = getattr(_ef, "THREED_SHAPE_ABI", None)
    if (type(revision) is not int or revision != 2 or
            not all(callable(getattr(api, name, None)) for name in _MODEL_SHAPE_CALLS + ("stl_mesh",))):
        raise NativeMissing(f"Missing THREED_SHAPE_ABI 2. {REBUILD}{_loaded()}")
    if host is not None and (getattr(api, "_host", None) is not host or
                             getattr(host, "_shape_api", None) is not api or
                             not all(getattr(host, name, None) is getattr(api, name)
                                     for name in _MODEL_SHAPE_CALLS)):
        raise NativeMissing(f"Stale THREED_SHAPE_ABI 2 bindings. {REBUILD}{_loaded()}")
    return api


_MODEL_YAW_CALLS = (
    "_knn_edge_histogram",
    "_edge_histogram",
    "_dominant_angle", "_yaw_from_angles",
)


def model_yaw_api(host=None):
    """Require a complete model orientation kernel before starting the world server."""
    require(MIN_VERSION, "model orientation")
    api = getattr(_ef, "threedyaw", None)
    revision = getattr(_ef, "THREED_YAW_ABI", None)
    if (type(revision) is not int or revision != 2 or
            not all(callable(getattr(api, name, None)) for name in _MODEL_YAW_CALLS)):
        raise NativeMissing(f"Missing THREED_YAW_ABI 2. {REBUILD}{_loaded()}")
    if host is not None and (getattr(api, "_host", None) is not host or
                             getattr(host, "_yaw_api", None) is not api or
                             not all(getattr(host, name, None) is getattr(api, name)
                                     for name in _MODEL_YAW_CALLS)):
        raise NativeMissing(f"Stale THREED_YAW_ABI 2 bindings. {REBUILD}{_loaded()}")
    return api


# the road kernels' interfaces by name (require_abi); AUTOBAHN_LANE_M: the lane width the Autobahn signs' layouts stand on
# (roads.LANE_W's motorway, deautobahn.LANE_M)
ROAD_ABIS = {"SNAP_JUNCTIONS_ABI": 2, "OSM_WAY_LANES_ABI": 1, "UNDERPASS_ABI": 2, "WIDTH_REJECTED_ABI": 2,
             "AUTOBAHN_LANE_M": 3.7,
             # an older module has tunnel_sections_buried and tunnel_chain_nodes too, with other floors (2: and
             # LevelLayer.rules with other tunnel ends; 3: tunnel_clear_lanes with other arguments, gradebins with
             # other ground at tunnel mouths; 4: LevelLayer.rules with bridges that go on past an underpass)
             "TUNNEL_SHAPE_ABI": 4,
             # an older module has gradebins, railprofile, railseam and roadsys too, with other bridge ends and tracks
             "BRIDGE_ENDS_ABI": 3, "RAIL_DECKS_ABI": 1,
             "ROADEND_CIRCLES_ABI": 1,
             # the approaches of imported 3dmr bridges (threedmr.bridge_approach_kernel)
             "MODEL_BRIDGE_ABI": 1}


def require_abi(name, want, what):
    """Raise NativeMissing unless the module's interface constant `name` is `want` (a module with a high enough VERSION
    can still be another branch's build, without the kernel or with its older arguments)."""
    have = getattr(_ef, name, None) if _ef is not None else None
    if have != want:
        raise NativeMissing(f"{what} needs {name} {want}, this native module (earthfast) has "
                            f"{'none' if have is None else have}: {REBUILD}{_loaded()}")


def dem_sample(lat, lon, zoom, tile, from_lat, max_tiles, sparse_min, sparse_ratio, sparse_group, fetch, polar):
    """Service Rust's elevation requests with no native frame across a fetch or iterator."""
    require(742, "dem_sample")
    require_abi("DEM_SAMPLE_ABI", 1, "dem_sample")
    state, (kind, data) = _ef.dem_begin(lat, lon, zoom, tile, from_lat, max_tiles, sparse_min,
                                        sparse_ratio, sparse_group)
    while kind != "done":
        if kind == "polar":
            kind, data = state.polar(polar(*data), lat, lon)
        else:
            # A generator may resize previously yielded tiles. Finish it before borrowing any array.
            kind, data = state.tiles([item for item in fetch(data)])
    return data


# Direct users of fast._ef.dem_sample share the same host and version checks.
if _ef is not None:
    _ef.dem_sample = dem_sample


def _process_module():
    require(726, "process readings")
    require_abi("PROCESS_READINGS_ABI", 1, "process readings")
    return _ef


# Keep one provider for process handles and counters for the lifetime of this interpreter.
# Tools that never read process data can still import fast without a compiled module.
_PROCESS_MODULE = _process_module() if getattr(_ef, "PROCESS_READINGS_ABI", None) == 1 else None


def process_api():
    return _PROCESS_MODULE if _PROCESS_MODULE is not None else _process_module()


def road_api():
    """The road kernels' interfaces, all of ROAD_ABIS (the server's start: refused there, or every cell of a mixed install
    was planned without its junctions, one warning each)."""
    for name, want in ROAD_ABIS.items():
        require_abi(name, want, "road planning")


def _host_memory_module():
    """The OS readers need a rebuilt 726 even on machines with no cgroup."""
    require(726, "host memory")
    require_abi("HOST_MEMORY_ABI", 1, "host memory")
    return _ef

# Keep the validated provider for this interpreter. Tools can still import fast
# without a local build until a caller needs the memory counters.
_HOST_MEMORY = _host_memory_module() if getattr(_ef, "HOST_MEMORY_ABI", None) == 1 else None


def host_memory_api():
    return _HOST_MEMORY if _HOST_MEMORY is not None else _host_memory_module()


def require_far_lease(what):
    """Raise NativeMissing unless the module speaks exactly the far slot lease interface this server's Python does
    (earthfast's FAR_LEASE_ABI: restore_batches' publish callable, restore_publish / restore_finished by lease,
    start_renewal through Server._far_admit). The VERSION counter cannot say it: two branches numbered different
    interfaces 682 (Codex r259 #1), and a binary of another interface with a higher number passed require()."""
    version = getattr(_ef, "VERSION", 0) if _ef is not None else None
    have = getattr(_ef, "FAR_LEASE_ABI", None) if _ef is not None else None
    species = getattr(_ef, "SPECIES_ABI", None) if _ef is not None else None
    look = getattr(_ef, "SNOWLOOK_ABI", None) if _ef is not None else None
    if version is None or version < MIN_VERSION or have != FAR_LEASE_ABI or species != SPECIES_ABI or look != SNOWLOOK_ABI:
        # (both sides in one line, versions and the command first: the launcher shows this as "Last error" cut at 400
        # characters, server_start_diagnostic; Codex r259p B1)
        raise NativeMissing(
            f"{what}: a mixed install (Python and native module from different sources): this Python needs earthfast "
            f"version {MIN_VERSION} with far slot lease interface {FAR_LEASE_ABI}, species interface {SPECIES_ABI} and "
            f"snow look interface {SNOWLOOK_ABI}, "
            + ("none was loaded" if version is None else
               f"the loaded one is version {version} with interface {'none' if have is None else have}"
               f", species interface {'none' if species is None else species}"
               f" and snow look interface {'none' if look is None else look}")
            + f": {REBUILD}{_loaded()}" + (f" (could not be loaded: {_IMPORT_ERROR})" if version is None else ""))
    lacks = [name for name in LATE_KERNELS if not callable(getattr(_ef, name, None))]
    if lacks:
        raise NativeMissing(f"{what}: the native module (earthfast version {version}) is older than this Python, "
                            f"it lacks {', '.join(lacks)}: {REBUILD}{_loaded()}")
    require(MIN_VERSION, what)          # (its other checks: road_swap_snapshot)


def far_owner_api():
    """Reject a stale extension before admitting the first far tile writer."""
    require_far_lease("far tile ownership")
    api = getattr(_ef, "farowner", None)
    if (getattr(_ef, "FAR_OWNER_ABI", None) != 2 or
            getattr(api, "FAR_LEASE_ABI", None) != FAR_LEASE_ABI or
            not all(callable(getattr(api, name, None)) for name in (
                "Lease", "AnchorGone", "init", "busy", "admit", "bind", "holds", "regen", "release", "join",
                "deleting", "deleted", "waiting", "wake", "drain", "dispatch", "start", "after"))):
        raise NativeMissing(f"Missing FAR_OWNER_ABI 2. {REBUILD}{_loaded()}")
    return api


def run_claimed(cf, job, args):
    """What a pool's worker runs for farowner.dispatch: job(*args) unless cf was cancelled first, the answer or the error
    (even a BaseException, as concurrent.futures' own work item) to cf. Python, not Rust: a far tile build waits for
    downloads, and a Rust frame on a waiting thread holds the exit up (fast.EXIT_WAIT_S) or crashes it."""
    if not cf.set_running_or_notify_cancel():
        return                      # (refused, or cancelled before a worker took it: never runs)
    try:
        result = job(*args)
    except BaseException as e:
        cf.set_exception(e)
    else:
        cf.set_result(result)


class _Missing:
    """In place of the module when it is missing or too old: every function raises NativeMissing when called (so that
    importing a module that binds kernels at import time still works, e.g. in the launcher)."""

    def __init__(self, version, what):
        self.version, self.what = version, what

    def __getattr__(self, name):
        def missing(*_a, **_k):
            require(self.version, f"{self.what} ({name})")
        return missing


@cache
def snow_clock():
    require(728, "snow refresh times")
    require_abi("SNOW_CLOCK_ABI", 1, "snow refresh times")
    return _ef


def slot_api():
    """Check the pooled shape writer before the server starts any work."""
    require(714, "pooled shape publication")
    if getattr(_ef, "SLOT_PLACE_ABI", None) != 1 or not callable(getattr(_ef, "slot_place", None)):
        raise NativeMissing(f"Missing SLOT_PLACE_ABI 1. {REBUILD}{_loaded()}")
    return _ef


def rockface_api():
    """The same namespace for the main server, spawned workers and source tools."""
    require(714, "far tile rock inputs")
    api = getattr(_ef, "rockface", None)
    if (getattr(_ef, "ROCK_INPUTS_ABI", None) != 1 or
            not all(callable(getattr(api, name, None)) for name in ("inputs", "tile_inputs", "rock"))):
        raise NativeMissing(f"Missing ROCK_INPUTS_ABI 1. {REBUILD}{_loaded()}")
    return api


def shadow_horizon(heights, res, pad, n, az, stop, growth, batch, pace):
    """Yield between batches without sleeping on a Rust stack or retaining a NumPy borrow."""
    require(742, "shadow horizon")
    require_abi("SHADOW_BATCH_ABI", 1, "shadow horizon")
    march = _ef.ShadowMarch(heights, res, pad, n, az, stop, growth, batch)
    while march.pending():
        pace()
        march.advance(heights)
    return march.finish()


def native(version, what):
    """The native module when it is loaded at VERSION >= version, else a stand-in whose functions raise NativeMissing."""
    try:
        require(version, what)
        return _ef
    except NativeMissing:
        return _Missing(version, what)


@cache
def snow_tables():
    require(728, "snow tables and road shares")
    require_abi("SNOW_TABLE_ABI", 1, "snow tables and road shares")
    return _ef


def segments(lines_hw):
    """(segs (m, 4) ax ay bx by, hw (m,)) of [(polyline (k, 2), half width)]."""
    import numpy as np
    segs, hws = [], []
    for pts, hw in lines_hw:
        p = np.asarray(pts, np.float64)[:, :2]
        if len(p) < 2:
            continue
        segs.append(np.hstack([p[:-1], p[1:]]))
        hws.append(np.full(len(p) - 1, float(hw)))
    if not segs:
        return np.zeros((0, 4)), np.zeros(0)
    return np.ascontiguousarray(np.vstack(segs)), np.ascontiguousarray(np.concatenate(hws))


def island_ring_rays(poly, lines_hw, c, rays, step, rmax, refine=False):
    """(rays, 2): the island's curb ring by rays from c, stopped by the polygon and the roads."""
    import numpy as np
    require(570, "island_ring_rays")
    segs, hw = segments(lines_hw)
    return _ef.island_ring_rays(np.ascontiguousarray(poly[:, :2], np.float64), segs, hw, float(c[0]), float(c[1]),
                                int(rays), float(step), float(rmax), bool(refine))


class Others:
    """furniture's (fid, half width, polyline) roads as segment arrays once, for clear() at every candidate."""

    def __init__(self, others):
        import numpy as np
        self.others = others
        require(1, "Others")
        ids = {}
        segs, half, owner = [], [], []
        for fid, h, line in others:
            p = np.asarray(line, np.float64)[:, :2]
            if len(p) < 2:
                continue
            k = ids.setdefault(fid, len(ids))
            segs.append(np.hstack([p[:-1], p[1:]]))
            half.append(np.full(len(p) - 1, float(h)))
            owner.append(np.full(len(p) - 1, k, np.int64))
        self.ids = ids
        self.segs = np.ascontiguousarray(np.vstack(segs)) if segs else np.zeros((0, 4))
        self.half = np.ascontiguousarray(np.concatenate(half)) if half else np.zeros(0)
        self.owner = np.ascontiguousarray(np.concatenate(owner)) if owner else np.zeros(0, np.int64)

    def clear(self, p, own, margin):
        """Is p (2+,) farther than each road's half width + margin from every road but own?"""
        return _ef.clear_of(self.segs, self.half, self.owner, float(p[0]), float(p[1]), self.ids.get(own, -1),
                            float(margin))


_GPU = None


def gpu():
    """The GPU's name when the kernels can run there (earthfast gpu.rs: Vulkan / DX12 / Metal), else None (none, an old
    module, or BNGE_GPU=0): the callers keep their CPU path. Found once (~0.4 s, the first call)."""
    global _GPU
    # (on Windows too since 2026-11-01, the user: "Gpu should be used where possible on both". It was off there from
    # 2026-10-23: 1.6.0's Windows players saw the game freeze in new places, a long compute dispatch possibly holding the
    # GPU the game draws with; the kernels now run in short submissions, each waited for: gpu.rs encode_blocks)
    if _GPU is None and os.environ.get("BNGE_GPU") == "0":
        _GPU = ""
    if _GPU is None:
        try:
            _GPU = _ef.gpu_name() or "" if getattr(_ef, "VERSION", 0) >= 58 else ""
        except Exception:
            _GPU = ""
        if _GPU and getattr(_ef, "VERSION", 0) >= 650:
            try:            # (once a process; in the server only its main process has a device: gpu_owner)
                _log().info("gpu: %s", _ef.gpu_info()["describe"])
            except Exception:
                pass
    return _GPU or None


# --- the GPU service's glue (earthfast gpu.rs; research report move 1, 2026-11-27) -----------------------------------
# One device in the server: its main process's (gpu_owner(), before the pools start: the block, far-tile and road
# processes inherit BNGE_GPU_OWNER and keep the CPU paths). Before each call gpu_now() asks the Deck's gate (a Steam
# Deck only while parked or loading); after it gpu_note() logs its time (DEBUG, INFO with BNGE_GPU_LOG=1) and every
# GPU_SUMMARY_S one INFO line of the calls and the CPU fallbacks since the last one.
GPU_LOG = os.environ.get("BNGE_GPU_LOG") == "1"
GPU_SUMMARY_S = 300.0
_gpu_sum = {"t0": None, "fallbacks": {}}
_gpu_gate_was = [None]      # the gate's last answer (its changes are logged)


def _log():
    import logging
    return logging.getLogger("earthd")


def gpu_owner():
    """This process alone makes a GPU device from now on (earthd's main, before it starts its worker processes)."""
    os.environ["BNGE_GPU_OWNER"] = str(os.getpid())


def gpu_now(kind, count=True):
    """May kind's kernel run on the GPU now (fast.gpu() and the Deck's gate, earthfast gpu_allowed)? A refusal is a
    CPU fallback (gpu_fallback) unless count is False (a caller choosing where to run it)."""
    if not gpu():
        return False
    if getattr(_ef, "VERSION", 0) < 650:
        return True
    ok = bool(_ef.gpu_allowed())
    if ok != _gpu_gate_was[0]:
        if _gpu_gate_was[0] is not None:      # (a Steam Deck: driving <-> parked / loading)
            _log().info("gpu: %s", "on the GPU again (parked or loading)" if ok else
                        "the CPU paths while driving (Steam Deck)")
        _gpu_gate_was[0] = ok
    if not ok and count:
        gpu_fallback(kind, "driving")
    return ok


def gpu_fallback(kind, reason):
    """kind's kernel ran on the CPU instead (reason: "driving", "failed", ...): counted for the summary, DEBUG."""
    f = _gpu_sum["fallbacks"]
    f[(kind, reason)] = f.get((kind, reason), 0) + 1
    _log().debug("gpu: %s on the CPU (%s)", kind, reason)
    _gpu_summary()


def gpu_note(kind, wall, cpu):
    """After a GPU call of kind on this thread (wall, cpu: its seconds as the caller timed them; the GPU side from
    earthfast gpu_last): one line (DEBUG, INFO with BNGE_GPU_LOG=1), and the summary when due."""
    st = _ef.gpu_last() if getattr(_ef, "VERSION", 0) >= 650 else None
    if st:
        _log().log(20 if GPU_LOG else 10,
                   "gpu: %s %.0f ms (CPU %.0f ms): %d submissions waited %.0f ms, longest %.1f ms, %.1f MB up, "
                   "%.1f MB back", kind, wall * 1e3, cpu * 1e3, st["submits"], st["wait_s"] * 1e3,
                   st["max_submit_s"] * 1e3, st["up_bytes"] / 1e6, st["down_bytes"] / 1e6)
    _gpu_summary()


def _gpu_summary(now=None):
    import time
    now = time.monotonic() if now is None else now
    if _gpu_sum["t0"] is None:
        _gpu_sum["t0"] = now
        return
    if now - _gpu_sum["t0"] < GPU_SUMMARY_S:
        return
    span, _gpu_sum["t0"] = now - _gpu_sum["t0"], now
    tot = _ef.gpu_stats(True) if getattr(_ef, "VERSION", 0) >= 650 else {}
    fb, _gpu_sum["fallbacks"] = _gpu_sum["fallbacks"], {}
    if not tot and not fb:
        return
    parts = [f"{k} {t['calls']} calls ({t['fails']} failed) {t['wall_s']:.1f} s, waited {t['wait_s']:.1f} s in "
             f"{t['submits']} submissions (longest {t['max_submit_s'] * 1e3:.1f} ms)" for k, t in sorted(tot.items())]
    if fb:
        parts.append("CPU fallbacks " + ", ".join(f"{k} {r} {n}" for (k, r), n in sorted(fb.items())))
    _log().info("gpu: the last %.0f s: %s", span, "; ".join(parts))


def perf_clean(v, strings=False, allowed=None):
    """v as an anonymous report may carry it, or None (native perfclean.rs: numbers, lists of numbers, small tables
    under plain names; strings only with strings=True; allowed: {name: None | [name, ...]}, the names it may have;
    perfstats.py)."""
    require(167, "perf_clean")
    return _ef.perf_clean(v, bool(strings), allowed)


def perf_step(v, steps):
    """The largest of steps (ascending) not above v."""
    require(167, "perf_step")
    return _ef.perf_step(float(v), [float(x) for x in steps])


def perf_fingerprint(kind, module, line):
    """An error's fingerprint: 8 hex characters of a hash of kind:module:line (no message, no value)."""
    require(167, "perf_fingerprint")
    return _ef.perf_fingerprint(str(kind), str(module), int(line))


def proc_tree(root):
    """(CPU seconds, resident MB) of process root and every process under it, or None (not Linux)."""
    require(167, "proc_tree")
    return _ef.proc_tree(int(root))


def ram_limit_mb(setting_gb, total_mb):
    """The server's RAM limit in MB (2^20 bytes): the settings page's Max RAM in GB (0: Auto) on a machine with
    total_mb of RAM (0: unknown); native membudget.rs."""
    require(257, "ram_limit_mb")
    return _ef.ram_limit_mb(float(setting_gb or 0.0), float(total_mb or 0.0))


def ram_auto_mb(total_mb):
    require(257, "ram_auto_mb")
    return _ef.ram_auto_mb(float(total_mb or 0.0))


def ram_tier(limit_mb):
    """'emergency', 'lean', 'small' or 'desktop' for a limit (MB)."""
    require(257, "ram_tier")
    return _ef.ram_tier(float(limit_mb))


def ram_desktop_sizes(limit_mb):
    """(DEM tiles, map data MB, shed MB, rotate MB, road processes at most, far processes at most) of the desktop tier
    for a limit (MB)."""
    require(257, "ram_desktop_sizes")
    return _ef.ram_desktop_sizes(float(limit_mb))


def ram_effective_mb(limit_mb, total_mb, avail_mb, reserve_mb):
    """The limit in force (MB): lowered while the system has less than reserve_mb available (avail < 0: unknown)."""
    require(257, "ram_effective_mb")
    return _ef.ram_effective_mb(float(limit_mb), float(total_mb), float(avail_mb), float(reserve_mb))


def ram_watch(limit_mb, total_mb, avail_mb, reserve_mb, over_s, since_shed_s, since_rotate_s, pools):
    """The memory watchdog's step: (action 'ok' / 'shed' / 'rotate' / 'wait', pool index, the limit in force MB);
    pools: [(its largest process's MB, has a backlog)]."""
    require(257, "ram_watch")
    return _ef.ram_watch(float(limit_mb), float(total_mb), float(avail_mb), float(reserve_mb), float(over_s),
                         float(since_shed_s), float(since_rotate_s), [(float(a), bool(b)) for a, b in pools])


def md_html(text, base, fold_details=False):
    """(html, [url, ...]): an add-on's Markdown (README, release notes) as the Add-ons page's safe HTML (native
    mdhtml.rs: our own tags only, links as indexes into the URL list; addons.py)."""
    require(166, "md_html")
    return _ef.md_html(str(text), str(base), bool(fold_details))


def _rows(parts):
    """(rows (n, 2) float64 contiguous, offsets (k + 1,) int64) of polylines (m, 2+)."""
    import numpy as np
    pts = [np.asarray(p, np.float64).reshape(len(p), -1)[:, :2] for p in parts]
    off = np.r_[0, np.cumsum([len(p) for p in pts])].astype(np.int64)
    return np.ascontiguousarray(np.concatenate(pts) if pts else np.zeros((0, 2))), off


class DeckMerge:
    """roads._merge_overlaps' pair pulls (native deckmerge.rs): lines (deck parts (k, 2+)), widths (m), pairs [(i, j)]
    of related parts, dual[p]: the pair's parts are one level's (the lower lifted to the higher)."""

    def __init__(self, lines, widths, pairs, dual, touch, dual_m):
        import numpy as np
        require(169, "deck_merge_round")
        self.xy, self.off = _rows(lines)
        self.widths = np.ascontiguousarray(np.asarray(widths, np.float64))
        self.pairs = np.ascontiguousarray(np.asarray(pairs, np.int64).reshape(-1, 2))
        self.dual = np.ascontiguousarray(np.asarray([bool(d) for d in dual], np.uint8))
        self.touch, self.dual_m = float(touch), float(dual_m)

    def round(self, zs):
        """([acc], [cnt], [up]) per part, one value per height of zs: the pairs' weighted heights of the other part
        (acc), their weights (cnt) and the lift of one level's twin carriageways (up)."""
        import numpy as np
        z = [np.asarray(v, np.float64) for v in zs]
        zoff = np.r_[0, np.cumsum([len(v) for v in z])].astype(np.int64)
        acc, cnt, up = _ef.deck_merge_round(self.xy, self.off, np.ascontiguousarray(np.concatenate(z) if z else
                                                                                      np.zeros(0)), zoff,
                                            self.widths, self.pairs, self.dual, self.touch, self.dual_m)
        cut = lambda a: [a[zoff[k]:zoff[k + 1]] for k in range(len(z))]      # noqa: E731
        return cut(acc), cut(cnt), cut(up)


def deck_ground_pins(ends, ground_lines, pin_road_m, pin_m):
    """(m, 2): of the deck ends (e, 2) the joints (another end within 0.5 m) an end of a ground line (k, 2+)
    pin_road_m or longer lies within pin_m of, per line and its first then last end (roads._ground_pins)."""
    import numpy as np
    require(169, "deck_ground_pins")
    gl, goff = _rows(ground_lines)
    return _ef.deck_ground_pins(np.ascontiguousarray(np.asarray(ends, np.float64).reshape(-1, 2)), gl, goff,
                                float(pin_road_m), float(pin_m))
def ucs4(values):
    """values (a numpy unicode array, else each one's str) as (n, width) uint32: its UCS-4 code points, NUL padded
    (the native string kernels' input: no Python string per value)."""
    import numpy as np
    a = np.asarray(values)
    if a.dtype.kind != "U":
        a = np.array([str(v) for v in a.tolist()], dtype=str)
    a = np.ascontiguousarray(a.reshape(-1), a.dtype.newbyteorder("="))
    w = a.dtype.itemsize // 4
    return a.view(np.uint32).reshape(len(a), w) if w else np.zeros((len(a), 0), np.uint32)


def way_tag_rows(codes, ids, idx):
    """(n,) int64 per record (codes: ucs4 of Overture source records, "w<id>@<version>") the tag set index of its way in
    a lane / rail shard (railtags.Ways: its sorted ids, their tag set indices): -1 without a way id or not in the
    shard, -2 for railtags.way_id to decide (non-ASCII after the digits, past int64). Native waytags.rs."""
    import numpy as np
    require(169, "way_tag_rows")
    return _ef.way_tag_rows(codes, np.ascontiguousarray(ids, np.int64), np.ascontiguousarray(idx, np.int32))


def lane_parts(codes, feature, start, end, ids, idx, tags, ask):
    """railtags.LaneTags.join's parts (native waytags.rs): (features (f,), [[(start, end, way id, tags), ...] each])
    of the rule rows codes (ucs4 of their records) of features feature (sorted), tags the shard's tag sets (its
    tags[k] or a new {} without), ask(k) -> (way id, tags) where railtags.way_id decides."""
    import numpy as np
    require(169, "lane_parts")
    return _ef.lane_parts(codes, np.ascontiguousarray(feature, np.int64), np.ascontiguousarray(start, np.float64),
                          np.ascontiguousarray(end, np.float64), np.ascontiguousarray(ids, np.int64),
                          np.ascontiguousarray(idx, np.int32), tags, ask)


def rail_seam_couple(xy, z, half, rxy, rz, off, rh, reach, slope, tol, max_move, grade):
    """railroadseam.couple's native work (railseam.rs): the moved bed heights (n,), or None when nothing moved. The
    roads flattened: their points rxy (m, 2), heights rz (m,), road r = rows off[r]:off[r + 1], half widths rh."""
    import numpy as np
    require(283, "rail_seam_couple")     # (283: a vertex keeps to its own band after the run-out)
    return _ef.rail_seam_couple(np.ascontiguousarray(xy, np.float64), np.ascontiguousarray(z, np.float64), float(half),
                                np.ascontiguousarray(rxy, np.float64), np.ascontiguousarray(rz, np.float64),
                                np.ascontiguousarray(off, np.int64), np.ascontiguousarray(rh, np.float64), float(reach),
                                float(slope), float(tol), float(max_move), float(grade))


def _lines_flat(lines):
    """(off (n + 1,) int64, xy (m, 2), half (n,)) of [(line (k, 2+), half width)]."""
    import numpy as np
    xy = [np.asarray(ln, np.float64)[:, :2] for ln, _h in lines]
    off = np.r_[0, np.cumsum([len(a) for a in xy])].astype(np.int64)
    return (off, np.ascontiguousarray(np.concatenate(xy) if xy else np.zeros((0, 2)), np.float64),
            np.array([float(h) for _ln, h in lines], np.float64))


def deck_ground_probe(lines, step, offs, fix, dirs, reach):
    """grading's bridges-in-the-elevation probe (deckground.rs): the sample points (m, 2) of lines [(line, half)]."""
    import numpy as np
    require(190, "deck_ground_probe")
    off, xy, half = _lines_flat(lines)
    return _ef.deck_ground_probe(off, xy, half, float(step), np.asarray(offs, np.float64), np.asarray(fix, np.float64),
                                 np.asarray(dirs, np.float64), float(reach))


def deck_ground_fit(lines, step, offs, fix, dirs, reach, z, masks, mask_of, slope, t0, t1, mask_m):
    """deckground.rs: (active (n,) bool, station offsets of the active decks (a + 1,), their rows (m, 6)) from the
    probe's heights z; masks [(line, half)], deck i's being masks[j] for j in mask_of[i]."""
    import numpy as np
    require(190, "deck_ground_fit")
    off, xy, half = _lines_flat(lines)
    moff, mxy, mhalf = _lines_flat(masks)
    mo = np.r_[0, np.cumsum([len(m) for m in mask_of])].astype(np.int64)
    mi = np.array([j for m in mask_of for j in m], np.int64)
    return _ef.deck_ground_fit(off, xy, half, float(step), np.asarray(offs, np.float64), np.asarray(fix, np.float64),
                               np.asarray(dirs, np.float64), float(reach), np.ascontiguousarray(z, np.float64),
                               moff, mxy, mhalf, mo, mi, float(slope), float(t0), float(t1), float(mask_m))


def deck_ground_apply(e, n, base, off, xy, half, soff, rows, blend, end):
    """deckground.rs: base (n,) lowered under the corrected decks, or None when nothing changes."""
    import numpy as np
    require(190, "deck_ground_apply")
    return _ef.deck_ground_apply(np.ascontiguousarray(e, np.float64), np.ascontiguousarray(n, np.float64),
                                 np.ascontiguousarray(base, np.float64), off, xy, half, soff, rows, float(blend),
                                 float(end))


def deck_capped(pts, z, la, box, test_box, flat, max_m, side_m, min_cross, near=(0.0, 0.0)):
    """grading.deck_capped's native work (underdeck.rs): (code, out) with code 0 z as it is, 1 z as float64, 2 out.
    near: m from the road's start and end that lie on an abutment's slope (a kernel without DECK_CAP_ABUT: as 0)."""
    import numpy as np
    require(169, "deck_capped")
    off, q, sv, lb, half = flat
    more = (float(near[0]), float(near[1])) if any(near) and hasattr(_ef, "DECK_CAP_ABUT") else ()
    return _ef.deck_capped(pts, np.ascontiguousarray(z, np.float64), np.ascontiguousarray(la, np.float64),
                           np.ascontiguousarray(box, np.float64), bool(test_box), off, q, sv,
                           np.ascontiguousarray(lb, np.float64), half, float(max_m), float(side_m), float(min_cross),
                           *more)


def photo_jpeg(rgb, quality, full_chroma):
    """RGB JPEG bytes for stored photos and previews."""
    import numpy as np
    require(563, "photo_jpeg")
    return _ef.photo_jpeg(np.asarray(rgb, np.uint8), quality, full_chroma)


def allocator_api():
    """Worker allocator, process priority and event-loop priority."""
    require(726, "worker allocator")
    require_abi("ALLOCATOR_ABI", 1, "worker allocator")
    return _ef
