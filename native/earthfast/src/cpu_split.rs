//! Convert CPU snapshots and masks at the Python boundary. The policy is
//! platform independent; this module never changes affinity or starts threads.
mod core;
use core::{Groups, Invalid, Request, Set};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::{PyFrozenSet, PySet},
};
type Obj<'py> = Bound<'py, PyAny>;
type Split<'py> = (Option<Bound<'py, PySet>>, Option<Bound<'py, PySet>>);
fn invalid(error: Invalid) -> PyErr {
    match error {
        Invalid::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
        Invalid::Infinite => PyOverflowError::new_err("cannot convert float infinity to integer"),
        Invalid::Empty => PyValueError::new_err("max() arg is an empty sequence"),
    }
}
fn requested(want: &Obj<'_>) -> PyResult<usize> {
    if !want.gt(0)? {
        return Ok(0);
    }
    match want.extract::<usize>() {
        Err(e) if e.is_instance_of::<PyOverflowError>(want.py()) => Ok(usize::MAX),
        other => other,
    }
}
fn ids(cpus: &Obj<'_>) -> PyResult<Set> {
    if cpus.is_none() {
        return Ok(Set::new());
    }
    cpus.try_iter()?.map(|v| v?.extract()).collect()
}
fn rows<'py>(cores: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    cores.try_iter()?.map(|c| c?.get_item(1)).collect()
}
fn snapshot(cores: &Obj<'_>) -> PyResult<Groups> {
    rows(cores)?.into_iter().map(|row| row.extract()).collect()
}
fn topology(cpus: &Set, saved: &Obj<'_>, siblings: &Obj<'_>) -> PyResult<Groups> {
    if saved.is_truthy()? {
        if let Some(groups) = core::saved_groups(snapshot(saved)?, cpus) {
            return Ok(groups);
        }
    }
    let mut sorted = cpus.iter().copied().collect::<Vec<_>>();
    sorted.sort_unstable();
    snapshot(&siblings.call1((sorted,))?)
}
fn widths(cores: &[Obj<'_>]) -> PyResult<Vec<usize>> {
    cores.iter().map(|row| row.len()).collect()
}
fn split<'py>(py: Python<'py>, cores: &[Obj<'py>], selected: &[bool]) -> PyResult<Split<'py>> {
    let server = PySet::empty(py)?;
    let game = PySet::empty(py)?;
    for (row, &take) in cores.iter().zip(selected) {
        let out = if take { &server } else { &game };
        for id in row.try_iter()? {
            out.add(id?)?;
        }
    }
    Ok((Some(server), Some(game)))
}

#[pyclass(frozen, module = "earthfast")]
struct CpuSplit;

#[pymethods]
impl CpuSplit {
    #[staticmethod]
    fn target(n: usize, share: f64, want: &Obj<'_>) -> PyResult<usize> {
        core::target(n, share, requested(want)?).map_err(invalid)
    }
    #[staticmethod]
    fn by_position<'py>(cores: &Obj<'py>, k: usize) -> PyResult<Split<'py>> {
        let groups = rows(cores)?;
        let selected = core::by_position(&widths(&groups)?, k).map_err(invalid)?;
        split(cores.py(), &groups, &selected)
    }
    #[staticmethod]
    fn plan<'py>(
        cores: &Obj<'py>,
        caps: Option<Vec<f64>>,
        share: f64,
        want: &Obj<'py>,
        mode: &str,
        minimum_fast: usize,
        epsilon: f64,
        details: bool,
    ) -> PyResult<Obj<'py>> {
        let py = cores.py();
        let groups = rows(cores)?;
        let caps = caps.unwrap_or_default();
        let count = requested(want)?;
        let text = if count == 0 {
            String::new()
        } else {
            want.str()?.to_string()
        };
        let plan = core::plan(
            &widths(&groups)?,
            &caps,
            Request {
                share,
                want: count,
                requested: &text,
                mode,
                minimum_fast,
                epsilon,
            },
        )
        .map_err(invalid)?;
        let (server, game) = match plan.selected {
            None => (None, None),
            Some(selected) => split(py, &groups, &selected)?,
        };
        if !details {
            return Ok((server, game, plan.how).into_pyobject(py)?.into_any());
        }
        // Use the already calculated top capacity. Recomputing max(caps)
        // per core made metadata construction quadratic on wide machines.
        let mut fast = None;
        let mut nfast = groups.len();
        let mut nslow = 0;
        if let Some(top) = plan.top {
            let mut cpus = Vec::new();
            for (group, cap) in groups.iter().zip(&caps) {
                if *cap >= top {
                    for cpu in group.try_iter()? {
                        cpus.push(cpu?);
                    }
                }
            }
            if !cpus.is_empty() {
                fast = Some(PyFrozenSet::new(py, cpus)?);
                nfast = caps.iter().filter(|&&c| c >= top).count();
                nslow = caps.iter().filter(|&&c| c < top).count();
            }
        }
        Ok((server, game, plan.how, fast, nfast, nslow)
            .into_pyobject(py)?
            .into_any())
    }
    #[staticmethod]
    fn native_threads(
        server: &Obj<'_>,
        cores: &Obj<'_>,
        siblings: &Obj<'_>,
        limit: usize,
    ) -> PyResult<Option<usize>> {
        if !server.is_truthy()? {
            return Ok(None);
        }
        if !cores.is_none() {
            let n = cores.len()?;
            if n > limit {
                return Ok(None);
            }
            let groups = snapshot(cores)?;
            let cpus = ids(server)?;
            return Ok(core::cap(n, limit, || core::intersects(&groups, &cpus)));
        }
        let n = siblings.call0()?.len()?;
        if n > limit {
            return Ok(None);
        }
        let mut sorted = ids(server)?.into_iter().collect::<Vec<_>>();
        sorted.sort_unstable();
        let assigned = siblings.call1((sorted,))?.len()?;
        Ok(core::cap(n, limit, || assigned))
    }
    #[staticmethod]
    fn groups(cpus: &Obj<'_>, saved: &Obj<'_>, siblings: &Obj<'_>) -> PyResult<Groups> {
        topology(&ids(cpus)?, saved, siblings)
    }
    #[staticmethod]
    fn full(
        server: &Obj<'_>,
        game: &Obj<'_>,
        saved: &Obj<'_>,
        siblings: &Obj<'_>,
        fast: &Obj<'_>,
        keep: i64,
    ) -> PyResult<Option<(Set, Set)>> {
        let game = ids(game)?;
        let groups = topology(&game, saved, siblings)?;
        let Some(left) = core::kept(&groups, &ids(fast)?, keep) else {
            return Ok(None);
        };
        let mut all = ids(server)?;
        all.extend(game);
        Ok(Some((all, left)))
    }
    #[staticmethod]
    fn boosted(
        server: &Obj<'_>,
        game: &Obj<'_>,
        saved: &Obj<'_>,
        siblings: &Obj<'_>,
        fast: &Obj<'_>,
        share: f64,
        minimum_fast: usize,
    ) -> PyResult<Option<Set>> {
        let server = ids(server)?;
        let game = ids(game)?;
        let groups = topology(&(&server | &game), saved, siblings)?;
        core::boost(server, &game, &groups, &ids(fast)?, share, minimum_fast).map_err(invalid)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CPU_SPLIT_ABI", 1)?;
    m.add_class::<CpuSplit>()
}
