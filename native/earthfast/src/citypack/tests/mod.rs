//! The port against the Python engine's own output on 300 footprints of a pack's area (fixtures/<pack>/): the geometry
//! kernel, the classifier's lookups and designs, and the meshes, with the pack's shipped tables
//! (server/data/citypacks/<pack>).
use std::path::PathBuf;

mod classify;
mod geom;
mod json;
mod mesh;

/// The pack whose shipped tables and fixtures the tests read (the only pack so far).
pub const PACK: &str = "scl";

pub fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("src/citypack/fixtures").join(PACK).join(name)
}

pub fn data() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../server/data/citypacks").join(PACK)
}
