//! Bridge the server's event-loop jobs to the preload queue. Only the two
//! live handles cross an await. No loop, executor or server is retained.
mod core;
use self::core::{far_from, same, Mode, Point, Queue, Request};
use pyo3::class::gc::{PyTraverseError, PyVisit};
use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::PyList;

type Job = Py<PyAny>;
type Plans = (Py<PyList>, Py<PyList>);

fn far(to: Point, limit: f64) -> impl Fn(Point) -> bool {
    far_from(to, limit, libm::cos, crate::py_hypot)
}

#[pyfunction]
fn preload_same(a: Point, b: Point, degrees: f64) -> bool {
    same(a, b, degrees)
}

#[pyfunction]
fn preload_far(a: Point, b: Point, limit: f64) -> bool {
    far(b, limit)(a)
}

// Partition in publication order in one linear pass. Keep the original
// list (and all its anchors) until set_abandoned confirms publication.
fn partition(plans: &Bound<'_, PyList>, remove: impl Fn(Point) -> bool) -> PyResult<Option<Plans>> {
    if plans.is_empty() {
        return Ok(None);
    }
    let gone = PyList::empty(plans.py());
    let kept = PyList::empty(plans.py());
    for entry in plans.iter() {
        let at = entry.get_item(1)?.extract()?;
        if remove(at) {
            gone.append(entry)?;
        } else {
            kept.append(entry)?;
        }
    }
    Ok((!gone.is_empty()).then(|| (gone.unbind(), kept.unbind())))
}

#[pyclass(module = "earthfast")]
struct PreloadQueue {
    q: Queue<Job>,
    limit: f64,
}

#[pymethods]
impl PreloadQueue {
    #[new]
    fn new(degrees: f64, limit: f64) -> Self {
        Self {
            q: Queue::new(degrees),
            limit,
        }
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for (_, job) in [&self.q.active, &self.q.pending].into_iter().flatten() {
            visit.call(job)?;
        }
        Ok(())
    }

    #[getter]
    fn job(&self, py: Python<'_>) -> Option<Job> {
        self.q.active.as_ref().map(|(_, j)| j.clone_ref(py))
    }

    #[getter]
    fn queued(&self, py: Python<'_>) -> Option<Job> {
        self.q.pending.as_ref().map(|(_, j)| j.clone_ref(py))
    }

    #[getter]
    fn last(&self) -> Option<(f64, f64, &'static str)> {
        self.q.last.map(|r| {
            let mode = match r.mode {
                Mode::Hover => "hover",
                Mode::Pick => "pick",
                Mode::Start => "start",
            };
            (r.at.0, r.at.1, mode)
        })
    }

    #[getter]
    fn gen(&self) -> u64 {
        self.q.generation
    }

    #[getter]
    fn closed(&self) -> bool {
        self.q.closed
    }

    fn accepts_start(&self, generation: u64) -> bool {
        !self.q.closed && self.q.generation == generation
    }

    fn request(
        &mut self,
        lat: &Bound<'_, PyAny>,
        lon: &Bound<'_, PyAny>,
        mode: &Bound<'_, PyAny>,
        make: &Bound<'_, PyAny>,
        plans: &Bound<'_, PyList>,
    ) -> PyResult<Option<(Job, Option<Plans>)>> {
        if self.q.closed {
            return Ok(None);
        }
        let intent = match mode.extract::<&str>()? {
            "hover" => Mode::Hover,
            "pick" => Mode::Pick,
            "start" => Mode::Start,
            other => return Err(PyKeyError::new_err(other.to_owned())),
        };
        let py = make.py();
        let at = (lat.extract()?, lon.extract()?);
        let remove = far(at, self.limit);
        let Some(drop_plans) = self.q.request(
            Request { at, mode: intent },
            || Ok(make.call1((lat, lon, mode))?.unbind()),
            |job| job.bind(py).setattr("dead", true),
            &remove,
        )?
        else {
            return Ok(None);
        };
        let split = if drop_plans {
            partition(plans, remove)?
        } else {
            None
        };
        Ok(self.queued(py).map(|job| (job, split)))
    }

    fn cancel(&mut self, to: Option<Point>, plans: &Bound<'_, PyList>) -> PyResult<Option<Plans>> {
        let py = plans.py();
        let remove = to.map(|point| far(point, self.limit));
        let gone = |at| remove.as_ref().is_none_or(|test| test(at));
        self.q
            .cancel(to.is_none(), gone, |job| job.bind(py).setattr("dead", true))?;
        partition(plans, gone)
    }

    fn start(&mut self, py: Python<'_>) -> PyResult<Option<Job>> {
        let next = self
            .q
            .start(|job| job.bind(py).getattr("dead")?.is_truthy())?;
        Ok(next.map(|j| j.clone_ref(py)))
    }

    fn finish(&mut self) {
        self.q.active = None;
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PRELOAD_QUEUE_ABI", 1)?;
    m.add_class::<PreloadQueue>()?;
    m.add_function(wrap_pyfunction!(preload_same, m)?)?;
    m.add_function(wrap_pyfunction!(preload_far, m)?)?;
    Ok(())
}
