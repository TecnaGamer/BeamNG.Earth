//! Python adapters for the same admission state used by the native host.
use super::core::{self, BudgetDecision};
use pyo3::prelude::*;

#[pyclass]
pub struct NetBucket(core::NetBucket);
#[pymethods]
impl NetBucket {
    #[getter]
    fn rate(&self) -> f64 {
        self.0.rate()
    }
    #[new]
    fn new(rate: f64, burst: f64, now: f64) -> Self {
        Self(core::NetBucket::new(rate, burst, now))
    }
    fn level(&mut self, now: f64) -> f64 {
        self.0.level(now)
    }
    fn wait_time(&mut self, now: f64, floor: f64) -> PyResult<f64> {
        self.0.wait_time(now, floor).map_err(super::zero_rate)
    }
    fn take(&mut self, now: f64, deadline: Option<f64>, floor: f64) -> PyResult<Option<f64>> {
        self.0.take(now, deadline, floor).map_err(super::zero_rate)
    }
    fn try_take(&mut self, now: f64, reserve: f64) -> bool {
        self.0.try_take(now, reserve)
    }
    fn pause(&mut self, now: f64, until: f64) {
        self.0.pause(now, until)
    }
    fn set_rate(&mut self, now: f64, rate: f64) {
        self.0.set_rate(now, rate)
    }
}

#[pyclass]
pub struct NetBreaker(core::NetBreaker);
#[pymethods]
impl NetBreaker {
    #[getter]
    fn open_s(&self) -> f64 {
        self.0.open_s()
    }
    #[getter]
    fn open_until(&self) -> f64 {
        self.0.open_until()
    }
    #[getter]
    fn trips(&self) -> u64 {
        self.0.trips()
    }
    #[new]
    fn new(threshold: i64, window: f64, open_s: f64, max_open: f64) -> Self {
        Self(core::NetBreaker::new(threshold, window, open_s, max_open))
    }
    #[getter]
    fn state(&self) -> &'static str {
        self.0.state()
    }
    fn allow(&mut self, now: f64) -> (bool, bool, f64) {
        self.0.allow(now)
    }
    fn may_try(&self, now: f64) -> bool {
        self.0.may_try(now)
    }
    fn is_open(&self) -> bool {
        self.0.is_open()
    }
    fn release_probe(&mut self) {
        self.0.release_probe()
    }
    fn success(&mut self) -> bool {
        self.0.success()
    }
    fn failure(&mut self, now: f64) -> bool {
        self.0.failure(now)
    }
    fn trip(&mut self, now: f64, seconds: f64) {
        self.0.trip(now, seconds)
    }
}

#[pyclass]
pub struct NetBudget(core::NetBudget);
#[pymethods]
impl NetBudget {
    #[new]
    fn new(
        soft: Option<i64>,
        hard: Option<i64>,
        predownload_share: f64,
        warning_share: f64,
        repeat_s: f64,
    ) -> Self {
        Self(core::NetBudget::new(
            soft,
            hard,
            predownload_share,
            warning_share,
            repeat_s,
        ))
    }
    fn check(&mut self, used: i64, kind: &str, now: f64) -> BudgetDecision {
        self.0.check(used, kind, now)
    }
    fn reset(&mut self) -> bool {
        self.0.reset()
    }
}

#[pyclass]
pub struct NetBackoff(core::Backoff);
#[pymethods]
impl NetBackoff {
    #[new]
    #[pyo3(signature=(base_s,max_s=None))]
    fn new(base_s: f64, max_s: Option<f64>) -> Self {
        Self(core::Backoff::new(base_s, max_s))
    }
    #[getter]
    fn base_s(&self) -> f64 {
        self.0.base_s
    }
    #[getter]
    fn max_s(&self) -> f64 {
        self.0.max_s
    }
    #[getter]
    fn failures(&self) -> u64 {
        self.0.failures
    }
    #[getter]
    fn until(&self) -> Option<f64> {
        self.0.until
    }
    #[setter]
    fn set_until(&mut self, value: Option<f64>) {
        self.0.until = value
    }
    fn due(&self, now: f64) -> bool {
        self.0.due(now)
    }
    fn failed(&mut self, now: f64) -> bool {
        self.0.failed(now)
    }
    fn ok(&mut self) {
        self.0.ok()
    }
}
