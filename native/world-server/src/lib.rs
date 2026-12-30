//! Native world server logic shared with the launcher and Python bridge.

#[allow(clippy::manual_is_multiple_of)]
#[path = "../../earthfast/src/cpu_detection/core.rs"]
pub mod cpu_detection;
#[path = "../../earthfast/src/cpu_split/core.rs"]
pub mod cpu_split;
pub mod gantry;
pub mod geodesy;
pub mod guide_ink;
pub mod gravity;
pub mod highway_routes;
pub mod host;
pub mod guide_mesh;
pub mod membudget;
pub mod colour;
pub mod placement;
pub mod route_marker;
pub mod rebase;
pub mod route_stations;
pub mod server_flags;
pub mod sign_geometry;
pub mod staging;
pub mod sign_pavement;
pub mod startup;
pub mod sign_layout;
pub mod terrain;
pub mod sun_fit;
