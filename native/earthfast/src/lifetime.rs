//! Value-only launcher policy. The host owns all threads, handles, signals,
//! imports and blocking operations, including both waits on taskkill.
mod core;
use self::core::{Action, Decision, Stop};
use pyo3::prelude::*;

#[pyfunction]
fn life_can_arm(linux: bool, known_parent: bool, has_signal: bool) -> bool {
    core::can_arm(linux, known_parent, has_signal)
}

#[pyfunction]
fn life_taskkill_tree(pid: &str) -> (Vec<String>, u32) {
    let args = ["taskkill", "/T", "/F", "/PID", pid];
    (
        args.into_iter().map(String::from).collect(),
        core::REAP_SECONDS,
    )
}

/// Return the stop plan, or an empty plan and whether to warn before retry.
#[pyfunction]
fn life_watch_step(
    server: bool,
    opened: bool,
    code: u32,
    warned: bool,
) -> (Vec<(&'static str, u32)>, bool) {
    match core::observe(server, opened, code, warned) {
        Decision::Stop(reason) => (plan(reason, true), false),
        Decision::Retry { warn } => (Vec::new(), warn),
    }
}

#[pyfunction]
fn life_group_stop() -> Vec<(&'static str, u32)> {
    plan(Stop::ParentGone, false)
}

fn plan(reason: Stop, windows: bool) -> Vec<(&'static str, u32)> {
    reason
        .actions(windows)
        .iter()
        .map(|action| match *action {
            Action::Drain(s) => ("drain", s),
            Action::TerminateTree(s) => ("tree", s),
            Action::SignalGroup => ("signal", 0),
            Action::Notify => ("notify", 0),
            Action::CloseLog => ("close", 0),
            Action::Grace(s) => ("grace", s),
        })
        .collect()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LIFETIME_ABI", 2)?;
    m.add("LIFE_POLL_SECONDS", core::POLL_SECONDS)?;
    m.add_function(wrap_pyfunction!(life_can_arm, m)?)?;
    m.add_function(wrap_pyfunction!(life_taskkill_tree, m)?)?;
    m.add_function(wrap_pyfunction!(life_watch_step, m)?)?;
    m.add_function(wrap_pyfunction!(life_group_stop, m)?)?;
    Ok(())
}
