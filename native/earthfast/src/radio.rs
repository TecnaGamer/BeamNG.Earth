//! Earth Radio's Python wrappers (R1_PLAN.md 1.1; slice S10): `radio_parse_rb/fcc/wd/yp/nwr/nws`, `radio_build_db`,
//! `radio_horizon` and `class RadioTuner`, thin pyo3 shims over the `radio` crate (feature `db`). S0 links the crate
//! only, behind earthfast's off-by-default `radio` feature: nothing here is registered with the module, so
//! `VERSION` and `fast.MIN_VERSION` are unchanged. (The crate is `::radio`: this module shadows the bare name.)

use ::radio as _;
