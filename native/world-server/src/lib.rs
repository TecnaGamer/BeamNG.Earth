//! Native world server logic shared with the launcher and Python bridge.

#[allow(clippy::manual_is_multiple_of)]
#[path = "../../earthfast/src/cpu_detection/core.rs"]
pub mod cpu_detection;
#[path = "../../earthfast/src/cpu_split/core.rs"]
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
