//! Python worker/executor references remain owned by the sampling loop.
mod core;
use core::{Gate, Policy, Report};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat};

#[pyclass(module = "earthfast")]
struct RamGate {
    state: Gate,
    policy: Policy,
}

#[pymethods]
impl RamGate {
    #[new]
    fn new(
        enter_n: u64,
        leave_frac: f64,
        relax_s: f64,
        floor_mb: f64,
        hard_hold_s: f64,
        low_s: f64,
        shed_share: f64,
    ) -> Self {
        Self {
            state: Gate::default(),
            policy: Policy {
                enter_n,
                leave_frac,
                relax_s,
                floor_mb,
                hard_hold_s,
                low_s,
                shed_share,
            },
        }
    }
    #[getter]
    fn on(&self) -> bool {
        self.state.since.is_some()
    }
    #[getter]
    fn n(&self) -> u64 {
        self.state.n
    }
    #[getter]
    fn since(&self) -> Option<f64> {
        self.state.since
    }

    fn step(&mut self, limit: f64, total: f64, eff: f64, now: f64) -> (bool, bool) {
        self.state.step(&self.policy, limit, total, eff, now)
    }

    fn pressure(
        &mut self,
        limit: f64,
        total: f64,
        eff: f64,
        now: f64,
        over_since: Option<f64>,
    ) -> (bool, f64, Option<f64>, f64, (bool, bool), bool) {
        let p = self
            .state
            .pressure(&self.policy, limit, total, eff, now, over_since);
        (
            p.floor,
            p.effective,
            p.over_since,
            p.elapsed,
            p.gate,
            p.stop_burst,
        )
    }

    fn note(
        &self,
        on: bool,
        now: f64,
        since: Option<f64>,
        said: bool,
        changed: bool,
    ) -> (Option<f64>, bool, f64) {
        core::note(on, now, since, said, changed)
    }

    fn warning(&self, said: bool, over_since: Option<f64>, elapsed: f64) -> bool {
        self.policy.warning(said, over_since, elapsed)
    }
    fn share(&self, effective: f64, processes: usize) -> f64 {
        self.policy.share(effective, processes)
    }
}

/// No temporary list of process sizes. Preserve the sampled Python value
/// (including integers) and its first position in a tie.
#[pyfunction]
fn ram_pool_candidate<'py>(
    mbs: &Bound<'py, PyDict>,
    pids: &Bound<'py, PyAny>,
    pool: &Bound<'py, PyAny>,
    sizes: &Bound<'py, PyDict>,
) -> PyResult<(Bound<'py, PyAny>, bool)> {
    let zero = PyFloat::new(mbs.py(), 0.).into_any();
    let mut big: Option<Bound<'py, PyAny>> = None;
    for pid in pids.try_iter()? {
        let item = mbs.get_item(pid?)?.unwrap_or_else(|| zero.clone());
        if let Some(prev) = big.as_ref() {
            if !item.gt(prev)? {
                continue;
            }
        }
        big = Some(item);
    }
    let big = big.unwrap_or(zero);
    let backlog = pool.getattr("inflight")?.gt(pool.getattr("workers")?)?;
    if let Some(name) = pool.getattr_opt("name")? {
        let name = name.str()?;
        if big.gt(0)? && name.is_truthy()? {
            let previous = sizes.get_item(&name)?;
            if previous.is_none() || big.gt(previous.unwrap())? {
                sizes.set_item(&name, &big)?;
            }
        }
    }
    Ok((big, backlog))
}

fn add_pool(
    report: &mut Report,
    mbs: &Bound<'_, PyDict>,
    pool: &Bound<'_, PyAny>,
    pids: Vec<i64>,
    stopping: bool,
) -> PyResult<()> {
    let mut values = Vec::with_capacity(pids.len());
    for &pid in &pids {
        if report.unseen(pid) {
            if let Some(mb) = mbs.get_item(pid)? {
                values.push(mb.extract()?);
            }
        }
    }
    if !values.is_empty() {
        let mut name = match pool.getattr_opt("name")? {
            Some(n) => n.str()?.to_str()?.to_owned(),
            None => "pool".to_owned(),
        };
        if stopping {
            name.push_str(" (stopping)");
        }
        report.record(name, pids, values);
    }
    Ok(())
}

#[pyfunction]
fn ram_pool_summary(
    mbs: &Bound<'_, PyDict>,
    me: i64,
    pools: &Bound<'_, PyAny>,
    bursts: &Bound<'_, PyAny>,
    sample: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let main = mbs.get_item(me)?.map(|x| x.extract()).transpose()?;
    let mut report = Report::new(me, main, mbs.py().version_info() >= (3, 12));
    for p in pools.try_iter()? {
        let p = p?;
        let pids = sample.call1((&p,))?.get_item(1)?.extract()?;
        add_pool(&mut report, mbs, &p, pids, false)?;
    }
    for b in bursts.try_iter()? {
        let b = b?;
        let pids = b
            .call_method0("draining_pids")
            .and_then(|x| x.try_iter()?.map(|v| v?.extract()).collect())
            .unwrap_or_default();
        add_pool(&mut report, mbs, &b, pids, true)?;
    }
    let mut rest = Vec::new();
    for (pid, mb) in mbs.iter() {
        if report.unseen(pid.extract()?) {
            rest.push(mb.extract()?);
        }
    }
    Ok(report.finish(rest))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RAM_WATCH_ABI", 2)?;
    m.add_class::<RamGate>()?;
    m.add_function(wrap_pyfunction!(ram_pool_candidate, m)?)?;
    m.add_function(wrap_pyfunction!(ram_pool_summary, m)?)?;
    Ok(())
}
