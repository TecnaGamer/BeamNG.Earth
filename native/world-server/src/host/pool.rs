//! Worker progress and scheduling decisions. No executor calls or locks.
use std::collections::{HashMap, VecDeque};

#[cfg(any(target_os = "linux", test))]
fn cpu_ticks(stat: &[u8]) -> Option<u64> {
    // A task's name can include ')' and non-UTF-8 bytes.
    let tail = &stat[stat.iter().rposition(|&b| b == b')')? + 1..];
    let mut fields = tail
        .split(|b| b.is_ascii_whitespace())
        .filter(|s| !s.is_empty());
    if fields.next()? == b"Z" {
        return None;
    }
    let parse = |s| std::str::from_utf8(s).ok()?.parse::<u64>().ok();
    let user = parse(fields.nth(10)?)?;
    user.checked_add(parse(fields.next()?)?)
}

#[cfg(target_os = "linux")]
pub fn process_cpu(pid: u32) -> Option<f64> {
    use std::sync::OnceLock;
    static TICK: OnceLock<f64> = OnceLock::new();
    let ticks = TICK.get_or_init(|| {
        unsafe extern "C" {
            fn sysconf(name: std::ffi::c_int) -> std::ffi::c_long;
        }
        // SAFETY: sysconf takes a single integer. Linux _SC_CLK_TCK is 2.
        let tick = unsafe { sysconf(2) };
        if tick > 0 {
            tick as f64
        } else {
            100.
        }
    });
    let stat = std::fs::read(format!("/proc/{pid}/stat")).ok()?;
    Some(cpu_ticks(&stat)? as f64 / ticks)
}

#[cfg(windows)]
pub fn process_cpu(pid: u32) -> Option<f64> {
    use std::ffi::c_void;
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut c_void;
        fn GetProcessTimes(
            h: *mut c_void,
            created: *mut u64,
            exited: *mut u64,
            kernel: *mut u64,
            user: *mut u64,
        ) -> i32;
        fn CloseHandle(h: *mut c_void) -> i32;
    }
    // SAFETY: query-only handle, closed once before returning. Each FILETIME
    // has two DWORDs; aligned u64 buffers hold all eight bytes.
    unsafe {
        let h = OpenProcess(0x1000, 0, pid);
        if h.is_null() {
            return None;
        }
        let (mut c, mut e, mut k, mut u) = (0, 0, 0, 0);
        let ok = GetProcessTimes(h, &mut c, &mut e, &mut k, &mut u);
        CloseHandle(h);
        (ok != 0).then(|| (k as u128 + u as u128) as f64 / 1e7)
    }
}

#[cfg(not(any(target_os = "linux", windows)))]
pub fn process_cpu(_: u32) -> Option<f64> {
    None
}

#[derive(Default)]
struct History {
    samples: VecDeque<(f64, f64)>,
    seen: bool,
}
#[derive(Default)]
pub struct Watch {
    histories: HashMap<u32, History>,
    // Among equal CPU fractions the first process observed wins, even
    // when an executor returns its workers in a different order later.
    order: Vec<u32>,
}

pub type Usage = (u32, f64, f64, f64);
#[derive(PartialEq, Debug)]
pub enum Progress {
    Unreadable,
    Short,
    Measured(Usage),
}

pub fn due(now: f64, last: f64, every: f64) -> bool {
    now - last >= every
}

impl Watch {
    pub fn sample<E>(
        &mut self,
        now: f64,
        window: f64,
        readings: impl IntoIterator<Item = Result<(u32, Option<f64>), E>>,
    ) -> Result<(), E> {
        for h in self.histories.values_mut() {
            h.seen = false
        }
        for reading in readings {
            let (pid, Some(seconds)) = reading? else {
                continue;
            };
            let h = self.histories.entry(pid).or_insert_with(|| {
                self.order.push(pid);
                History::default()
            });
            h.seen = true;
            h.samples.push_back((now, seconds));
            // Keep the last sample at or before the start of the window.
            while h.samples.len() > 2 && h.samples[1].0 <= now - window {
                h.samples.pop_front();
            }
        }
        self.histories.retain(|_, h| h.seen);
        self.order.retain(|pid| self.histories.contains_key(pid));
        Ok(())
    }

    pub fn first_sample(&self, pid: u32) -> bool {
        self.histories
            .get(&pid)
            .is_some_and(|h| h.samples.len() == 1)
    }

    pub fn progress(&self) -> Progress {
        if self.order.is_empty() {
            return Progress::Unreadable;
        }
        let mut best: Option<Usage> = None;
        for pid in &self.order {
            let h = &self.histories[pid].samples;
            if h.len() < 2 {
                continue;
            }
            let (t0, c0) = h[0];
            let (t1, c1) = h[h.len() - 1];
            if t1 <= t0 {
                continue;
            }
            let used = c1 - c0;
            let over = t1 - t0;
            if best.is_none_or(|(_, u, t, _)| used / over > u / t) {
                best = Some((*pid, used.max(0.), over, c1));
            }
        }
        best.map_or(Progress::Short, Progress::Measured)
    }
}

#[derive(PartialEq, Debug)]
pub enum Decision {
    Wait,
    Ceiling,
    Missing,
    Idle(Usage),
    Busy(Usage),
}
pub fn overdue<E>(
    ran: f64,
    limit: f64,
    ceiling: f64,
    busy: f64,
    progress: impl FnOnce() -> Result<Progress, E>,
) -> Result<Decision, E> {
    if ran < limit {
        return Ok(Decision::Wait);
    }
    if ran >= limit * ceiling {
        return Ok(Decision::Ceiling);
    }
    Ok(match progress()? {
        Progress::Unreadable => Decision::Missing,
        Progress::Short => Decision::Wait,
        Progress::Measured(v) if v.1 < busy * v.2 => Decision::Idle(v),
        Progress::Measured(v) => Decision::Busy(v),
    })
}

pub fn cap(gated: bool, over: bool, relaxed: bool, workers: usize) -> Option<usize> {
    (gated && over).then(|| {
        if relaxed {
            workers.div_ceil(2).max(1)
        } else {
            1
        }
    })
}

pub fn open<E>(
    now: f64,
    slot: f64,
    mut cap: usize,
    held: impl IntoIterator<Item = Result<f64, E>>,
) -> Result<bool, E> {
    for t in held {
        if now - t? < slot {
            cap -= 1;
            if cap == 0 {
                return Ok(false);
            }
        }
    }
    Ok(true)
}

#[derive(PartialEq, Debug)]
pub enum Action {
    Wait,
    Renew,
    Stock,
    Rotate,
    Give,
}
pub struct Generation {
    pub workers: usize,
    pub tasks: usize,
    pub jobs: usize,
    pub kept: bool,
    pub active: usize,
    pub queued: bool,
    pub running: bool,
    pub unusable: bool,
    pub spare: bool,
    pub cooldown: bool,
}
impl Generation {
    pub fn next(&self) -> Action {
        let full = !self.kept && self.jobs >= self.tasks.saturating_mul(self.workers);
        if self.unusable && self.active == 0 && (self.queued || (full && self.running)) {
            // A broken full generation cannot simply rotate. Wait for the
            // restart delay and renew, retaining its queued jobs throughout.
            // (Before 1.10.1 only a submit renewed it: a generation that filled
            // while broken asked for a rotation, refused, for good, and every
            // later road, tree and far building job waited in the queue.)
            if self.cooldown {
                Action::Wait
            } else {
                Action::Renew
            }
        } else if full && self.active == 0 && (self.queued || self.running) {
            // An idle full generation returns memory immediately. Draining
            // pools rotate only if more work is queued.
            if self.spare {
                Action::Rotate
            } else {
                Action::Stock
            }
        } else if !full && self.queued && self.active < self.workers {
            Action::Give
        } else {
            Action::Wait
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn proc_stat_uses_final_bracket_and_skips_zombies() {
        assert_eq!(
            cpu_ticks(b"42 (a ) \xff) S 1 2 3 4 5 6 7 8 9 10 11 12 13"),
            Some(23)
        );
        assert_eq!(cpu_ticks(b"42 (a) Z 1 2 3 4 5 6 7 8 9 10 11 12"), None);
        assert_eq!(cpu_ticks(b"partial"), None);
    }
    #[test]
    fn history_keeps_order_and_forgets_retired_workers() {
        let mut w = Watch::default();
        let record = |w: &mut Watch, t, rows: Vec<(u32, Option<f64>)>| {
            w.sample(t, 10., rows.into_iter().map(Ok::<_, ()>)).unwrap()
        };
        assert_eq!(w.progress(), Progress::Unreadable);
        record(&mut w, 0., vec![(7, Some(1.)), (4, Some(4.))]);
        assert_eq!(w.progress(), Progress::Short);
        record(&mut w, 5., vec![(4, Some(5.)), (7, Some(2.))]);
        assert_eq!(w.progress(), Progress::Measured((7, 1., 5., 2.)));
        record(&mut w, 15., vec![(4, Some(3.)), (7, None)]);
        assert_eq!(w.progress(), Progress::Measured((4, 0., 10., 3.)));
        record(&mut w, 20., vec![]);
        assert_eq!(w.progress(), Progress::Unreadable);
    }
    #[test]
    fn overdue_short_circuits_and_keeps_threshold() {
        let no_read = || -> Result<Progress, ()> { panic!("unexpected progress read") };
        assert_eq!(overdue(9., 10., 3., 0.05, no_read), Ok(Decision::Wait));
        assert_eq!(overdue(30., 10., 3., 0.05, no_read), Ok(Decision::Ceiling));
        let usage = (7, 1., 20., 18.);
        assert_eq!(
            overdue(10., 10., 3., 0.05, || Ok::<_, ()>(Progress::Measured(
                usage
            ))),
            Ok(Decision::Busy(usage))
        );
    }
    #[test]
    fn gated_slots_expire_and_stop_counting_at_cap() {
        assert_eq!(cap(true, true, true, 3), Some(2));
        assert_eq!(cap(true, false, true, 3), None);
        assert_eq!(open(120., 120., 1, [Ok(0.), Ok(1.), Err(())]), Ok(false));
        assert_eq!(open(120., 120., 1, [Ok::<_, ()>(0.)]), Ok(true));
    }
    #[test]
    fn external_holder_gets_one_more_sample() {
        let mut w = Watch::default();
        for n in 1..=2 {
            w.sample(n as f64, 10., [Ok::<_, ()>((17, Some(0.)))])
                .unwrap();
            assert_eq!(w.first_sample(17), n == 1);
            assert!(!w.first_sample(18));
        }
    }

    #[test]
    fn a_kept_generation_goes_on_past_its_jobs() {
        let mut g = Generation {
            workers: 1,
            tasks: 2,
            jobs: 2,
            kept: true,
            active: 0,
            queued: true,
            running: true,
            unusable: false,
            spare: false,
            cooldown: false,
        };
        assert_eq!(g.next(), Action::Give);
        g.queued = false;
        assert_eq!(g.next(), Action::Wait);
        g.kept = false;
        assert_eq!(g.next(), Action::Stock);
    }

    #[test]
    fn broken_and_draining_generations() {
        let mut g = Generation {
            workers: 2,
            tasks: 3,
            jobs: 6,
            kept: false,
            active: 0,
            queued: false,
            running: true,
            unusable: true,
            spare: false,
            cooldown: true,
        };
        assert_eq!(g.next(), Action::Wait);
        g.cooldown = false;
        assert_eq!(g.next(), Action::Renew);
        g.unusable = false;
        assert_eq!(g.next(), Action::Stock);
        g.running = false;
        assert_eq!(g.next(), Action::Wait);
        g.queued = true;
        g.spare = true;
        assert_eq!(g.next(), Action::Rotate);
        g.jobs = 0;
        assert_eq!(g.next(), Action::Give);
    }
}
