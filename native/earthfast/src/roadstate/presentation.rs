//! Convert plain snapshots only. Sampling, publication and the lock stay in the caller.
use super::{
    display::{coverage, HourlyLevels, Levels, Patch, Presentation, Tile},
    py::roadstate_targets,
    NL,
};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn roadstate_coverage(patches: Vec<Patch>, held: Vec<Patch>) -> (Vec<Tile>, Vec<bool>) {
    coverage(patches, held)
}

type Samples = (
    Vec<Tile>,
    Vec<HourlyLevels>,
    Vec<usize>,
    Vec<usize>,
    Option<Vec<i64>>,
);
type Update = (Vec<Option<Levels>>, Vec<Tile>, usize);

#[pyclass(frozen, module = "earthfast")]
struct RoadDisplay(Presentation);

#[pymethods]
impl RoadDisplay {
    #[new]
    #[pyo3(signature=(order,covered,second,field,max_delay,samples))]
    fn new(
        py: Python<'_>,
        order: Vec<Tile>,
        covered: Vec<bool>,
        second: i64,
        field: bool,
        max_delay: i64,
        samples: Option<Samples>,
    ) -> PyResult<Self> {
        let rows = if let Some((halo, states, sites, centres, offsets)) = samples {
            Some(roadstate_targets(
                py, halo, states, sites, second, centres, offsets,
            )?)
        } else {
            None
        };
        Presentation::prepare::<NL>(order, covered, rows, second, field, max_delay)
            .map(Self)
            .ok_or_else(|| PyValueError::new_err("roadstate: one cover and target per tile"))
    }

    fn advance(
        &self,
        shown: Vec<Vec<i64>>,
        players: Vec<Tile>,
        budget: usize,
        cursor: usize,
    ) -> PyResult<Update> {
        let result = self
            .0
            .advance(shown, &players, budget, cursor)
            .ok_or_else(|| {
                PyValueError::new_err("roadstate_ease: one shown, target, ready and urgent a tile")
            })?;
        Ok((result.staged, result.changed, result.cursor))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_DISPLAY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(roadstate_coverage, m)?)?;
    m.add_class::<RoadDisplay>()
}
