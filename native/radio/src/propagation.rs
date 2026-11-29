//! Propagation (the plan's `prop.rs`; R1_PLAN 1.1; slice S9).
//!
//! FM class fit to the FCC class distances, AM groundwave, night skywave, sun elevation and the night factor, seeded
//! shadowing, quality and reach. Maths through `libm`; seeds from the station key. Checked against published
//! references (the FCC class table, NOAA solar positions), never by running the add-on.
