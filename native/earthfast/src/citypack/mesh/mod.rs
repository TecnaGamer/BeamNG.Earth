//! The building mesher: a Design on its footprint into a Sink.
pub mod building;
pub mod roof;
pub mod sink;

pub use building::{draw, LODS};
pub use roof::drawn_roof;
pub use sink::Sink;
