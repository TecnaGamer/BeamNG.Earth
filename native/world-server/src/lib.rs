//! Native world server logic shared with the launcher and Python bridge.
// Share the extension's deterministic projection and compensated norm.
#[path = "../../earthfast/src/dm/ops.rs"]
pub mod dm;
#[path = "../../earthfast/src/norm.rs"]
mod norm;
pub use norm::py_hypot;
#[path = "../../earthfast/src/geotiles/grid.rs"]
pub mod geotiles;
#[path = "../../earthfast/src/host/bridge_steps.rs"]
pub mod bridge_steps;

pub mod cpu_detection;
pub mod cpu_split;
pub mod geodesy;
pub mod gravity;
pub mod host;
pub mod membudget;
pub mod placement;
pub mod rebase;
pub mod server_flags;
pub mod staging;
pub mod startup;
pub mod terrain;
