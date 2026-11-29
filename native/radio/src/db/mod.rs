//! The station DB (R1_PLAN 1.1, 4.1, 4.2; slice S8).
//!
//! Built whole from the union of the source cells within 230 km and swapped in whole, never patched. Records are
//! sorted by key before merging, so cells in any order give the same bytes (a shuffled-input test). Its cache key
//! holds `RADIO_DB_FORMAT`, the cell set, every input file's sha256, the enabled sources and the region rules'
//! version.

pub mod build;
pub use crate::region;
mod digest;

pub use build::{build_db, BuildError, BuildInputs, RadioDb, RADIO_DB_FORMAT};
