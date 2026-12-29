//! The ground a bus or railway station keeps for itself (server/busstationkeep.py) and the bays a parked bus may
//! stand at (server/busstationpark.py). Clean float64 input is worked on here; anything else takes the same steps
//! by NumPy's own operations (each file's `general` part), so that errors, warnings, layouts and NaNs are NumPy's.
//! What other modules answer (to_frame, yard_polys, layout_bays, lane_blocked ...) is asked of them, in the order the
//! Python asked. Never what waits for a download (stations_near, ground, elev): that is asked by the Python itself.
mod gather;
mod keep;
mod park;
mod steps;

use crate::{
    busstation::{self, open, Point, Sdf},
    dm::Dm,
    dmmatmul::dot1,
};
use pyo3::{
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PyTuple},
};
use steps::*;

type Obj<'py> = Bound<'py, PyAny>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BUS_GROUND_ABI", 2)?;
    m.add_function(wrap_pyfunction!(keep::bus_keep_init, m)?)?;
    m.add_function(wrap_pyfunction!(keep::bus_keep_bool, m)?)?;
    m.add_function(wrap_pyfunction!(keep::bus_keep_depth, m)?)?;
    m.add_function(wrap_pyfunction!(keep::bus_keep_contains, m)?)?;
    m.add_function(wrap_pyfunction!(keep::bus_keep_push_out, m)?)?;
    m.add_function(wrap_pyfunction!(keep::bus_keep_nearest_edge, m)?)?;
    m.add_function(wrap_pyfunction!(gather::bus_keep_stations, m)?)?;
    m.add_function(wrap_pyfunction!(gather::bus_keep_rail_stations, m)?)?;
    m.add_function(wrap_pyfunction!(park::bus_park_heading, m)?)?;
    m.add_function(wrap_pyfunction!(park::bus_park_on_pavement, m)?)?;
    m.add_function(wrap_pyfunction!(park::bus_park_bays, m)?)?;
    m.add_function(wrap_pyfunction!(park::bus_park_spots, m)?)
}
