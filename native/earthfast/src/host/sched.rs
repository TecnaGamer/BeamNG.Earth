//! The deadline scheduler (architecture v2, phase V1: ~/bnge-tests/archv2/DESIGN.md sections 3.2 and 3.3), behind
//! BNE_V2_HOST=on (server/v2host.py). Off, nothing here runs and the server's executors are today's.
//!
//! Every piece of work is a job: a lane (a kind of worker with a number of slots: the server's own CPU work, or a set
//! of worker processes), a class (P0 safety ... P5 late), a deadline, the place (anchor) it is for, and optionally a
//! single-flight key. The host owns threads, calls and futures. Only numeric job IDs cross
//! the scheduling boundary, so no Rust frame surrounds a Python job or wait.
//!
//! Rules (DESIGN 3.2):
//! - Strict class order, then earliest deadline first. A P0 job may take one slot beyond its lane's cap (the urgent
//!   slot): collision never waits behind anything. P4 (speculative) only takes a slot that leaves another free; P5
//!   (late) only an idle lane. A P2+ job waiting longer than STARVE_S takes the next slot when no P2+ job of its lane
//!   runs (as the road processes' "low" jobs were never starved before).
//! - A job that waits for another job never holds a slot: `block()` gives its slot back while it waits (`wait()`,
//!   pools.result_running under the switch), and the job it waits for inherits its class and deadline (`boost`).
//! - Cancel by place: `cancel_place(aid)` (a teleport left the anchor) drops its queued jobs at once (their futures
//!   raise pools.Abandoned) and flags its running ones (`sched_cancelled()`, read by xproc's cancel checks; a job
//!   waiting on a worker process has that process restarted when it does not give up within its grace: pools.SlotPool).
//!   New jobs of a place left are refused until `uncancel_place` (the teleport did not happen).
//! - Adaptive CPU (DESIGN 3.3): the adaptive lanes' slots in use follow a target between `min` and `max` threads,
//!   down at once when the game's frame time rises above its own baseline (the pose's frameMs / frameMaxMs) or the
//!   machine's CPU pressure (Linux PSI) is high, up one at a time while both have room. Threads that run P0 / P1 work
//!   keep the process's priority; the others run below it (Linux nice +BACKGROUND_NICE per thread, Windows
//!   THREAD_PRIORITY_BELOW_NORMAL; not SCHED_IDLE while the jobs hold Python's GIL: an idle-class holder that the OS
//!   never runs on a busy PC would stall the event loop waiting for the GIL).
//! - Lateness per class (finish - deadline) and queue waits are kept for the stats line.
//!
//! Scheduling order never changes what a job makes: outputs stay byte-identical (the jobs are the same functions).
use std::cell::RefCell;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Instant;

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[path = "sched/core.rs"]
mod policy;
pub use policy::*;

/// threads at most (running, blocked and idle)
const THREADS_MAX: usize = 256;
/// idle threads kept per tier; more end after IDLE_S
const KEEP_IDLE: usize = 2;
const IDLE_S: f64 = 30.0;
/// the background tier's niceness above the process's (Linux)
#[cfg(target_os = "linux")]
const BACKGROUND_NICE: i32 = 5;

#[cfg(target_os = "linux")]
fn lower_thread() {
    extern "C" {
        fn gettid() -> i32;
        fn getpriority(which: i32, who: u32) -> i32;
        fn setpriority(which: i32, who: u32, prio: i32) -> i32;
    }
    const PRIO_PROCESS: i32 = 0;
    // SAFETY: plain system calls on this thread's own id
    unsafe {
        let tid = gettid() as u32;
        let now = getpriority(PRIO_PROCESS, tid);
        setpriority(PRIO_PROCESS, tid, (now + BACKGROUND_NICE).min(19));
    }
}

#[cfg(windows)]
fn lower_thread() {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentThread() -> isize;
        fn SetThreadPriority(thread: isize, priority: i32) -> i32;
    }
    const THREAD_PRIORITY_BELOW_NORMAL: i32 = -1;
    // SAFETY: GetCurrentThread's pseudo handle needs no closing
    unsafe {
        SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_BELOW_NORMAL);
    }
}

#[cfg(not(any(target_os = "linux", windows)))]
fn lower_thread() {}

// The host serializes queue changes with publication of the corresponding
// Future. None of the scheduling data owns a reference to a Python object.
#[pyclass(module = "earthfast")]
pub struct SchedCore {
    core: Core<(), u64>,
    adapt: Adapt,
    clock: Instant,
    token: Arc<()>,
    idle: [usize; 2],
    threads: [usize; 2],
    seq: u64,
    stop: bool,
}

struct Cur {
    token: Arc<()>,
    id: u64,
    cancel: Arc<AtomicBool>,
}

thread_local! {
    static CUR: RefCell<Option<Cur>> = const { RefCell::new(None) };
}

impl SchedCore {
    fn current(&self) -> Option<u64> {
        CUR.with(|c| c.borrow().as_ref().filter(|c| Arc::ptr_eq(&c.token, &self.token)).map(|c| c.id))
    }

    fn now(&self) -> f64 {
        self.clock.elapsed().as_secs_f64()
    }
}

/// Is the job this thread runs (of any scheduler) cancelled (its place left)? False off a job thread.
#[pyfunction]
pub fn sched_cancelled() -> bool {
    CUR.with(|c| c.borrow().as_ref().is_some_and(|c| c.cancel.load(Ordering::SeqCst)))
}

#[pymethods]
impl SchedCore {
    #[new]
    fn new(min_threads: usize, max_threads: usize) -> Self {
        let adapt = Adapt::new(min_threads, max_threads);
        Self {
            core: Core::new(adapt.cur), adapt, clock: Instant::now(), token: Arc::new(()),
            idle: [0; 2], threads: [0; 2], seq: 0, stop: false,
        }
    }

    /// A lane of cap slots (adaptive: they count against the CPU target; urgent: a P0 job may take one more): its
    /// index.
    #[pyo3(signature = (name, cap, adaptive = false, urgent = true))]
    fn lane(&mut self, name: &str, cap: usize, adaptive: bool, urgent: bool) -> usize {
        self.core.add_lane(LaneSpec { name: name.to_string(), cap, adaptive, urgent })
    }

    /// (id, queued). A shared job uses its existing future. Refusal has no id.
    fn enqueue(&mut self, lane: usize, cls: u8, due: Option<f64>, place: Option<i64>,
               key: Option<String>) -> PyResult<(Option<u64>, bool)> {
        if self.stop {
            return Err(PyRuntimeError::new_err("cannot schedule new futures after shutdown"));
        }
        if lane >= self.core.lanes() {
            return Err(PyValueError::new_err("no such lane"));
        }
        let cls = cls.min(CLASSES as u8 - 1);
        let now = self.now();
        let deadline = now + due.unwrap_or(DUE_S[cls as usize]);
        let handle = self.core.next_id();
        Ok(match self.core.submit(lane, cls, deadline, place, key, (), handle, now) {
            Submitted::Queued(id) => (Some(id), true),
            Submitted::Attached(id, ..) => (self.core.handle(id).copied(), false),
            Submitted::Refused(..) => (None, false),
        })
    }

    /// Wake an idle thread (tier, None) or reserve a new one (tier, sequence).
    fn wake(&mut self) -> Option<(usize, Option<u64>)> {
        if self.stop {
            return None;
        }
        let now = self.now();
        let c = self.core.peek(0, now)?;
        if c >= 2 && self.idle[1] > 0 && self.core.peek(1, now).is_some() {
            return Some((1, None));
        }
        if self.idle[0] > 0 {
            return Some((0, None));
        }
        if self.threads() >= THREADS_MAX {
            return None;
        }
        let tier = usize::from(c >= 2);
        self.threads[tier] += 1;
        self.seq += 1;
        Some((tier, Some(self.seq - 1)))
    }

    fn retire(&mut self, background: bool) {
        let n = &mut self.threads[usize::from(background)];
        *n = n.saturating_sub(1);
    }

    #[staticmethod]
    fn background() {
        lower_thread();
    }

    /// Positive job ID, zero to park, or None to exit. An idle reservation
    /// ends when the host returns from its condition wait, even on error.
    fn take(&mut self, background: bool, timed_out: bool) -> Option<u64> {
        if self.stop {
            return None;
        }
        if let Some(job) = self.core.pick(u8::from(background), self.now()) {
            CUR.with(|c| *c.borrow_mut() = Some(Cur {
                token: self.token.clone(), id: job.id, cancel: job.cancel,
            }));
            return Some(job.id);
        }
        let idle = &mut self.idle[usize::from(background)];
        if timed_out && *idle >= KEEP_IDLE {
            return None;
        }
        *idle += 1;
        Some(0)
    }

    fn resumed(&mut self, background: bool) {
        let n = &mut self.idle[usize::from(background)];
        *n = n.saturating_sub(1);
    }

    fn finish(&mut self, ok: bool) {
        if let Some(id) = self.current() {
            self.core.done(id, ok, self.now());
            CUR.with(|c| *c.borrow_mut() = None);
        }
    }

    fn cancel_place(&mut self, place: i64) -> (Vec<u64>, usize) {
        let (dropped, flagged) = self.core.cancel_place(place);
        (dropped.into_iter().map(|(_, id)| id).collect(), flagged)
    }

    fn uncancel_place(&mut self, place: i64) {
        self.core.uncancel_place(place);
    }

    fn reset_places(&mut self) {
        self.core.reset_places();
    }

    fn is_left(&self, place: i64) -> bool {
        self.core.is_left(place)
    }

    #[pyo3(signature = (waiting_for = None))]
    fn block(&mut self, waiting_for: Option<u64>) -> bool {
        let Some(me) = self.current() else { return false };
        if let (Some(id), Some((class, deadline))) = (waiting_for, self.core.class_deadline(me)) {
            self.core.boost(id, class, deadline);
        }
        self.core.block(me)
    }

    fn unblock(&mut self) {
        if let Some(id) = self.current() {
            self.core.unblock(id);
        }
    }

    fn cancelled(&self) -> bool {
        sched_cancelled()
    }

    /// Check cancellation before the deadline, just as in the wait loop.
    fn wait_status(&self, blocked: bool, elapsed: f64, timeout: Option<f64>) -> (bool, bool) {
        (blocked && sched_cancelled(), timeout.is_some_and(|limit| elapsed >= limit))
    }

    fn note_pressure(&mut self, text: &str) {
        if let Some(psi) = pressure(text) {
            let n = self.adapt.note_psi(psi, self.now());
            self.core.set_target(n);
        }
    }

    /// The pose's frame times (ms; None when the mod sends none) and whether the player waits for us. -> target.
    #[pyo3(signature = (mean_ms, max_ms = None, hold = false))]
    fn note_frame(&mut self, mean_ms: Option<f64>, max_ms: Option<f64>, hold: bool) -> usize {
        let n = self.adapt.note_frame(mean_ms.unwrap_or(f64::NAN), max_ms.unwrap_or(f64::NAN), hold, self.now());
        self.core.set_target(n);
        n
    }

    fn set_target(&mut self, n: usize) {
        self.adapt.fixed = true;
        self.adapt.cur = n.max(1);
        self.core.set_target(n);
    }

    fn target(&self) -> usize {
        self.core.target()
    }

    fn pending(&self) -> usize {
        self.core.queued_len()
    }

    fn running(&self) -> usize {
        self.core.running_len()
    }

    fn threads(&self) -> usize {
        self.threads[0] + self.threads[1]
    }

    /// {"target", "baseMs", "psi", "lanes": {name: [busy, urgent, queued, cap]}, "classes": {"P0": {...}}}; reset:
    /// the samples cleared (one stats line per interval).
    #[pyo3(signature = (reset = true))]
    fn stats<'py>(&mut self, py: Python<'py>, reset: bool) -> PyResult<Bound<'py, PyDict>> {
        let (stats, lanes, target, base, psi) = {
            let st = self;
            let stats = if reset {
                std::mem::take(&mut st.core.stats)
            } else {
                st.core.stats.clone()
            };
            let lanes: Vec<(String, (usize, usize, usize, usize))> =
                (0..st.core.lanes()).map(|l| (st.core.lane_name(l).to_string(), st.core.lane_load(l))).collect();
            (stats, lanes, st.core.target(), st.adapt.base_ms, st.adapt.psi)
        };
        let d = PyDict::new(py);
        d.set_item("target", target)?;
        d.set_item("baseMs", base)?;
        d.set_item("psi", psi)?;
        let ld = PyDict::new(py);
        for (name, load) in lanes {
            ld.set_item(name, load)?;
        }
        d.set_item("lanes", ld)?;
        let cd = PyDict::new(py);
        for (c, mut s) in stats.into_iter().enumerate() {
            let e = PyDict::new(py);
            e.set_item("done", s.done)?;
            e.set_item("failed", s.failed)?;
            e.set_item("dropped", s.dropped)?;
            e.set_item("refused", s.refused)?;
            e.set_item("missed", s.missed)?;
            e.set_item("lateP50", pct(&mut s.late, 50.0))?;
            e.set_item("lateP95", pct(&mut s.late, 95.0))?;
            e.set_item("lateMax", pct(&mut s.late, 100.0))?;
            e.set_item("waitP50", pct(&mut s.wait, 50.0))?;
            e.set_item("waitP95", pct(&mut s.wait, 95.0))?;
            e.set_item("waitMax", pct(&mut s.wait, 100.0))?;
            cd.set_item(format!("P{c}"), e)?;
        }
        d.set_item("classes", cd)?;
        Ok(d)
    }

    fn drain(&mut self, lane: usize) -> Vec<u64> {
        self.core.drain_lane(lane).into_iter().map(|(_, id)| id).collect()
    }

    fn lane_live(&self, lane: usize) -> usize {
        self.core.lane_live(lane)
    }

    fn stop(&mut self, cancel_futures: bool) -> Vec<u64> {
        self.stop = true;
        if !cancel_futures {
            return Vec::new();
        }
        // Global shutdown cancels in submission order across all lanes.
        let ids = self.core.pending_ids();
        for l in 0..self.core.lanes() {
            self.core.drain_lane(l);
        }
        ids
    }
}

/// The process jobs' classes (pools.SlotPool): (function name, class); the others take their lane's.
const PROC_CLASSES: &[(&str, u8)] = &[
    ("plan_first", 0),
    ("roads_geo", 1),
    ("roads_tile", 1),
    ("terrain_patch", 1),
    ("plan_cell", 1),
    ("veg_geo", 2),
    ("veg_geo_many", 2),
    ("roadsurf_area", 3),
    ("navgraph", 2),
    ("signs_tile", 2),
    ("far_buildings_tile", 3),
    ("skyline_tile", 3),
    ("far_bridge_tile", 3),
    ("far_geo", 3),
    ("traffic_geo", 3),
    ("prebuild_geo_skin", 4),
];

/// (class, place) of a process job f(*args) on a lane of class default (pools.SlotPool): PROC_CLASSES by f's name
/// (a decorator's __wrapped__, a wrapper's .fn / .func looked through); the place is args[0] when f's first parameter is "aid".
#[pyfunction]
pub fn sched_classify(f: &Bound<'_, PyAny>, args: &Bound<'_, PyTuple>, default: u8) -> (u8, Option<i64>) {
    let mut g = f.clone();
    for _ in 0..4 {             // (decorators' __wrapped__, revisit.StaleJob's .fn, functools.partial's .func)
        if let Ok(w) = g.getattr("__wrapped__") {
            g = w;
            continue;
        }
        if g.getattr("__code__").is_err() {
            if let Ok(inner) = g.getattr("fn").or_else(|_| g.getattr("func")) {
                g = inner;
                continue;
            }
        }
        break;
    }
    let name: Option<String> = g.getattr("__name__").ok().and_then(|n| n.extract().ok());
    let cls = name.as_deref().and_then(|n| PROC_CLASSES.iter().find(|(k, _)| *k == n)).map(|(_, c)| *c).unwrap_or(default);
    let first: Option<String> = g.getattr("__code__").ok()
        .and_then(|c| c.getattr("co_varnames").ok())
        .and_then(|v| v.get_item(0).ok())
        .and_then(|v| v.extract().ok());
    let place = if first.as_deref() == Some("aid") {
        args.get_item(0).ok().and_then(|a| a.extract::<i64>().ok())
    } else {
        None
    };
    (cls.min(CLASSES as u8 - 1), place)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SCHED_ABI", 1)?;
    m.add("SCHED_IDLE_S", IDLE_S)?;
    m.add_class::<SchedCore>()?;
    m.add_function(wrap_pyfunction!(sched_cancelled, m)?)?;
    m.add_function(wrap_pyfunction!(sched_classify, m)?)?;
    Ok(())
}

#[cfg(test)]
mod worker_tests {
    use super::*;

    #[test]
    fn which_thread() {
        let mut s = SchedCore::new(1, 2);
        let lane = s.lane("test", 1, false, true);
        assert!(s.wake().is_none());
        assert!(matches!(s.core.submit(lane, 2, 5., None, None, (), 1, 0.), Submitted::Queued(1)));
        assert_eq!(s.wake(), Some((1, Some(0))));
        assert_eq!(s.take(true, false), Some(1));
        assert!(s.block(None));
        assert!(matches!(s.core.submit(lane, 1, 5., None, None, (), 2, 0.), Submitted::Queued(2)));
        assert_eq!(s.wake(), Some((0, Some(1))));
        s.unblock();
        s.finish(true);
        assert_eq!(s.stop(true), vec![2]);
        assert_eq!(s.take(true, false), None);
    }

    #[test]
    fn pressure_and_deadlines() {
        let s = SchedCore::new(1, 2);
        assert_eq!(pressure("some avg10=3.50 avg60=1.0"), Some(3.5));
        assert_eq!(pressure("full avg10=4.5"), None);
        assert_eq!(s.wait_status(false, 1., Some(1.)), (false, true));
        assert_eq!(s.wait_status(false, 10., None), (false, false));
    }
}
