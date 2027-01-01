//! Native world server logic shared with the launcher and Python bridge.
// Share the extension's deterministic projection and compensated norm.
#[path = "../../earthfast/src/dm/ops.rs"]
pub mod dm;
#[path = "../../earthfast/src/norm.rs"]
mod norm;
pub use norm::py_hypot;
#[path = "../../earthfast/src/geotiles/grid.rs"]
pub mod geotiles;
pub mod tile_ownership;
#[path = "../../earthfast/src/host/bridge_steps.rs"]
pub mod bridge_steps;

#[allow(clippy::manual_is_multiple_of)]
#[path = "../../earthfast/src/cpu_detection/core.rs"]
pub mod cpu_detection;
#[path = "../../earthfast/src/cpu_split/core.rs"]
pub mod cpu_split;
pub mod gantry;
pub mod geodesy;
pub mod tile_search;
pub mod guide_ink;
pub mod gravity;
pub mod highway_routes;
pub mod road_levels;
pub mod host;
pub mod job_request;
pub mod guide_mesh;
pub mod membudget;
pub mod colour;
pub mod placement;
pub mod route_marker;
pub mod road_display;
pub mod rebase;
pub mod route_stations;
pub mod server_flags;
pub mod worker_init;
pub mod sign_geometry;
pub mod road_sites;
pub mod staging;
pub mod late_changes;
pub mod sign_pavement;
pub mod startup;
pub mod sign_layout;
pub mod terrain;
pub mod late_areas;
pub mod sun_fit;
pub mod road_delivery;
