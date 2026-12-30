//! memwatch.py samples the processes and pools and acts; the words of the player's "too low" note stay there.
mod core;
use core::{Gate, Policy, Report};
use pyo3::prelude::*;
use pyo3::types::PyDict;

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

/// The memory line's pools, biggest first. rows: (name, pids) per pool and stopping burst, sampled by the caller:
/// sampling takes the pools' lock, which no Rust frame may wait for.
#[pyfunction]
fn ram_pool_summary(
    mbs: &Bound<'_, PyDict>,
    me: i64,
    rows: Vec<(String, Vec<i64>)>,
) -> PyResult<String> {
    let main = mbs.get_item(me)?.map(|x| x.extract()).transpose()?;
    let mut report = Report::new(me, main, mbs.py().version_info() >= (3, 12));
    for (name, pids) in rows {
        let mut values = Vec::with_capacity(pids.len());
        for &pid in &pids {
            if report.unseen(pid) {
                if let Some(mb) = mbs.get_item(pid)? {
                    values.push(mb.extract()?);
                }
            }
        }
        report.record(name, pids, values);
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
    m.add_function(wrap_pyfunction!(ram_pool_summary, m)?)?;
    Ok(())
}
