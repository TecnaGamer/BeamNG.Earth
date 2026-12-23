//! BeamMP player sharing. Reuse the host's existing file and message
//! codecs while moving policy, scheduling and cache admission into Rust.
mod coverage;
mod markers;
mod planning;
mod receive;
mod send;

use pyo3::prelude::*;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MP_SHARE_ABI", 1)?;
    markers::register(m)?;
    planning::register(m)?;
    receive::register(m)?;
    send::register(m)
}
