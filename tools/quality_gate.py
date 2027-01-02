#!/usr/bin/env python3
"""Bounded foundation regression gate. Uses synthetic data, not a gameplay benchmark.

Run after installing server/requirements.txt, lupa and scipy and building tools/build_native.py.
The existing full server suite remains available through tools/run_tests.py; GitHub runs it on Linux (tools/ci_tests.py).
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "test_localization", "test_protocol", "test_protocol_agreement", "test_geodesy", "test_geo_ownership", "test_cache",
    "test_cpupin", "test_budget", "test_class_grid", "test_install", "test_updates", "test_selfupdate", "test_bmplaunch",
    "test_launcher_linux", "test_launcher_lifecycle", "test_areas", "test_areasonly", "test_areascenery", "test_launcher_update", "test_process_lifecycle", "test_worker_init", "test_srvrestart", "test_start_supervisor",
    "test_launcher_registry", "test_launcher_desktop", "test_windows_helpers",
    "test_traffic_arrays",
    "test_pose_flow",
    "test_connection_cleanup", "test_initial_loading", "test_tile_ownership", "test_matslots", "test_stream_reconnect",
    "test_far_camera", "test_tile_search",
    "test_netfetch", "test_mapdata", "test_rangeread", "test_grading", "test_late_changes", "test_deck_ground", "test_roadz", "test_roadz_inputs", "test_measured_lanes",
    "test_road_seams", "test_drivability", "test_determinism", "test_npyguard", "test_roadgeo", "test_roadlayoutcache", "test_jobworker", "test_job_request", "test_fast", "test_snowpack", "test_road_display", "test_restart",
    "test_rule_row_slice_refs",
    "test_far_rays",
    "test_catchup", "test_gpu_service",
    "test_revisit", "test_revisit_side", "test_revisitpack", "test_plancache", "test_bake_formats", "test_chunkcache", "test_pools",
    "test_photo_budget", "test_road_levels",
    "test_plan_neutral", "test_seamprobe", "test_ground_rules", "test_late_areas", "test_cip_pin",
    "test_cliff_selection",
    "test_prefetch_chain", "test_preload_place", "test_demand", "test_road_delivery", "test_roadwidth", "test_roadcorners",
    "test_sketchfab_assets", "test_subsea_tunnels", "test_tunnels",
    "test_map_screen", "test_road_forcing",
    "test_host_package", "test_carriageway_solver",
    "test_far_reveal",
    "test_portugal_imagery",
    "test_tile_votes", "test_road_sites",
    "test_rail_crossing_assets",
    "test_external_env", "test_addon_archive", "test_addonrun",
    "test_far_collect",
    "test_native_stress", "test_native_road_widths",
    "test_skirt_uv",
    "test_bridge_level_spans", "test_part_keys", "test_decisions",
    "test_texture_gutter",
    "test_linux_question",
    "test_far_jobs",
    "test_shape_river_port", "test_blockcache",
    "test_rock_grid",
    "test_barriers", "test_boundary_rendering",
    "test_far_sizes",
    "test_farpvs",
    "test_container",
    "test_warm_policy",
    "test_designs", "test_de_signs", "test_germany", "test_lane_rules", "test_regionaldata", "test_bdtopo",
    "test_apppaths", "test_env_keys",
    "test_wall_field",
    "test_check_locales_tool", "test_i18n_readable",
    "test_rock_mask",
    "test_species", "test_bridgerailings",
    "test_cliff_weight",
    "test_hklamps",
    "test_cliff_project",
    "test_hkbuildings",
    "test_cliff_tone",
    "test_worldlab",
    "test_pull_reports", "test_check_player_reports",
    "test_stock_hedges",
    # The ports against the Python they replaced, bit for bit, on both systems
    "test_rock_uv",
    "test_weather_port", "test_beaches_port", "test_lowroads_port", "test_portalclear_port", "test_bridgecurve_port",
    "test_native_frames", "test_sea_canopy_port", "test_fence_projection",
    "test_deckmerge", "test_surface", "test_beaches", "test_terrainprefill",
    "test_dem_mirror_port", "test_routeshields_port", "test_deshadow_port", "test_exit_guard",
    "test_highwayroutes_port", "test_signplacement_port", "test_signmesh_port", "test_routestations_port",
    "test_rock_ridge",
    "test_colormatch_port", "test_demsample_port", "test_launchwaits_port", "test_sessionpins_port",
    "test_rock_bands",
    "test_exit_network", "test_manifestfreeze", "test_pagesdata", "test_cippins",
    "test_cliff_join",
    "test_bakepack_port", "test_windturbines_port", "test_windturbines", "test_windturbines_global", "test_stale_refresh",
    "test_cliffstock", "test_cliff_compiled_stock", "test_cliff_stock_cache", "test_installer_kernels",
    "test_v2host", "test_quick_once", "test_prov_refresh", "test_provisional_follow", "test_terrain_files", "test_terrain_grids",
    "test_seatretry", "test_stockwaits_port", "test_provisional_port",
    # (GitHub runs these on Windows and every module on Linux: tools/ci_tests.py)
    # The far field and the mod's bridge decks. Not here: test_farglobal's rebase tests and four of test_far_mask_sidecar
    # read real elevation tiles over the network.
    "test_deckspans", "test_deckspans_port", "test_bridgelane304", "test_farrestore", "test_farwaits_port",
    "test_far_owner_races", "test_farstate", "test_farcover", "test_horizon", "test_port2125", "test_farfield",
    "test_traffic_offsets",
    # PRs #2443 to #2446. No network, game or local data (test_enginepatch skips its one look at an installed game;
    # test_sharedmem's real blocks are Windows' own, a file stands in for one elsewhere).
    "test_sharedmem", "test_worker_start", "test_enginepatch", "test_enginepatch_terfast", "test_ground_cut",
    "test_traffic_jbeam",
    "test_terrainpatch", "test_snow_flap", "test_road_revision",
    "test_traffic_dae",
    # PR #2335's car shapes. No network or game (each skips its one look at an installed game or Agent Traffic).
    "test_traffic_parts",
    "test_ambientagent", "test_ambientstock",
    "test_ambientmesh",
    "test_smoothroads",
)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--par", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=600, help="seconds per Python test module")
    ap.add_argument("--without-modules", action="store_true",
                    help="all but the Python test modules (CI runs those in shards: tools/ci_tests.py)")
    args = ap.parse_args()
    if args.par < 1 or args.timeout < 1:
        ap.error("--par and --timeout must be positive")
    # Optional cached-world tests must not silently change the CI workload on a developer's machine.
    os.environ.pop("BNGE_UPDATE_GOLDEN", None)
    os.environ["BNGE_QUALITY_GATE"] = "1"
    os.environ["BNGE_ROADGEO_REAL"] = "0"
    # Fail before tests instead of accepting skipped native/data-provider coverage.
    sys.path.insert(0, str(ROOT / "server"))
    import fast
    import duckdb
    import fsspec
    import lupa.luajit21
    import lupa.lua53
    import scipy.optimize       # test-only independent reference for the native carriageway QP
    fast.require_far_lease("quality gate")     # (the server's startup guard: names the far lease and species interfaces)
    print(f"Python {sys.version.split()[0]}, earthfast {fast._ef.VERSION}, "
          f"DuckDB {duckdb.__version__}, fsspec {fsspec.__version__}", flush=True)
    commands = [
        [sys.executable, "tools/check_player_reports.py"],
        [sys.executable, "tools/check_locales.py", "--require-all"],
        [sys.executable, "tools/run_tests.py", *MODULES, "--par", str(args.par),
         "--timeout", str(args.timeout), "--logs", "build/quality-tests"],
        [sys.executable, "tools/run_lua_tests.py"],
        [sys.executable, "tools/native_server_gate.py"],
        [sys.executable, "tools/native_drift.py"],
        [sys.executable, "tools/native_compare.py"],
        [sys.executable, "-m", "unittest", "tools.test_build_offline", "tools.test_ci_tests"],
        ["node", "--test", "mod/tests/test_mapmath.mjs", "server/tests/test_mapmath.mjs", "mod/tests/test_ui_lifecycle.mjs",
         "mod/tests/test_restart_box.mjs", "mod/tests/test_mainmenu_tile.mjs", "mod/tests/test_mapstops.mjs", "mod/tests/test_airconsent.mjs", "mod/tests/test_i18n.mjs", "mod/tests/test_autodrive_speed.mjs",
         "mod/tests/test_map3d_screen.mjs"],
        ["cargo", "test", "--locked", "--manifest-path", "native/serverlist/Cargo.toml"],
        [sys.executable, "tools/package.py", "--beammp", "--out", "build/quality-packages"],
    ]
    if args.without_modules:
        commands = [c for c in commands if "tools/run_tests.py" not in c]
    for command in commands:
        print("+ " + " ".join(command), flush=True)
        result = subprocess.run(command, cwd=ROOT)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
