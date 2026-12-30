//! Value bridge only. No connection, clock, message, tracker, or callable enters here.
use super::pose_policy::{self as policy, Check, Priority};
use pyo3::prelude::*;
use pyo3::types::PyTuple;

#[pyfunction]
fn pose_motion(
    sample: &Bound<'_, PyTuple>,
    now: f64,
    last: f64,
    threshold: f64,
    keep: f64,
) -> PyResult<(f64, bool, bool)> {
    let vx = sample.get_item(0)?.extract()?;
    let vy = sample.get_item(1)?.extract()?;
    let speed = crate::py_hypot(vx, vy);
    let loading = sample.getattr("teleport_pending")?.extract::<bool>()?;
    crate::gpu::note_pose(speed, loading);
    let (record, fast) = policy::fast(speed, now, last, threshold, keep);
    Ok((speed, record, fast))
}
#[pyfunction]
fn pose_hold(holding: bool, split: bool, elapsed: f64, calm: f64) -> Option<bool> {
    policy::hold(holding, split, elapsed, calm)
}
#[pyfunction]
fn pose_behind(age: Option<f64>, after: f64, map: bool) -> Option<bool> {
    policy::behind(age, after, map)
}
#[pyfunction]
fn pose_check(
    share: f64,
    below: bool,
    normal: bool,
    boost: bool,
    catching: bool,
    speed: f64,
    min: f64,
) -> &'static str {
    match policy::check(share, below, normal, boost, catching, speed, min) {
        Check::Disabled | Check::InUse => "skip",
        Check::Restart => "restart",
        Check::Moving => "sample",
        Check::Quiet => "quiet",
    }
}
#[pyfunction]
fn pose_priority(
    state: (bool, f64, bool, Option<f64>),
    behind: bool,
    now: f64,
    more: f64,
    calm: f64,
) -> &'static str {
    let (active, since, extended, calm_since) = state;
    let snapshot = policy::CatchUp {
        active,
        since,
        extended,
        calm_since,
    };
    match snapshot.priority(behind, now, more, calm) {
        Priority::Start => "start",
        Priority::Extend => "extend",
        Priority::Mark => "mark",
        Priority::Stop => "stop",
        Priority::Stay => "stay",
    }
}

#[pyfunction]
fn pose_moving(speed: f64, age: f64, minimum: f64, grace: f64) -> bool {
    policy::moving(speed, age, minimum, grace)
}
#[pyfunction]
fn pose_release(
    full: bool,
    moving: bool,
    done: bool,
    loaded: bool,
    age: f64,
    limits: (f64, f64),
) -> Option<&'static str> {
    policy::release(full, moving, done, loaded, age, limits)
}
#[pyfunction]
fn pose_map(open: bool, split: bool, now: f64, retry: f64) -> (Option<bool>, f64) {
    policy::map_split(open, split, now, retry)
}
#[pyfunction]
fn pose_zoom(eye: f64, reference: Option<f64>, factor: f64, ramp: f64) -> (bool, Option<f64>) {
    policy::zoom(eye, reference, factor, ramp)
}
#[pyfunction]
fn pose_pause(age: f64, max: f64) -> bool {
    policy::pause(age, max)
}
#[pyfunction]
fn pose_ready(progress: (usize, usize), traffic: bool) -> bool {
    policy::trackers::ready(progress, traffic)
}
#[pyfunction]
fn pose_visible(clearance: Option<f64>, limit: f64) -> bool {
    policy::trackers::visible(clearance, limit)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("POSE_FLOW_ABI", 1)?;
    m.add_function(wrap_pyfunction!(pose_motion, m)?)?;
    m.add_function(wrap_pyfunction!(pose_hold, m)?)?;
    m.add_function(wrap_pyfunction!(pose_behind, m)?)?;
    m.add_function(wrap_pyfunction!(pose_check, m)?)?;
    m.add_function(wrap_pyfunction!(pose_priority, m)?)?;
    m.add_function(wrap_pyfunction!(pose_moving, m)?)?;
    m.add_function(wrap_pyfunction!(pose_release, m)?)?;
    m.add_function(wrap_pyfunction!(pose_map, m)?)?;
    m.add_function(wrap_pyfunction!(pose_zoom, m)?)?;
    m.add_function(wrap_pyfunction!(pose_pause, m)?)?;
    m.add_function(wrap_pyfunction!(pose_ready, m)?)?;
    m.add_function(wrap_pyfunction!(pose_visible, m)?)?;
    Ok(())
}
