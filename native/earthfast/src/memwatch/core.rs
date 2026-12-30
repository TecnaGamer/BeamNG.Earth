//! Whole-server pressure, background admission and per-pool memory reports.
//! No system calls. The caller samples the executors and retains their identities
//! until the resulting action is accepted or refused.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write;

#[derive(Default)]
pub struct Gate {
    pub n: u64,
    pub since: Option<f64>,
}

pub struct Policy {
    pub enter_n: u64,
    pub leave_frac: f64,
    pub relax_s: f64,
    pub floor_mb: f64,
    pub hard_hold_s: f64,
    pub low_s: f64,
    pub shed_share: f64,
}

pub struct Pressure {
    pub floor: bool,
    pub effective: f64,
    pub over_since: Option<f64>,
    pub elapsed: f64,
    pub gate: (bool, bool),
    pub stop_burst: bool,
}

// This clock follows the background gate. The cache pressure clock has a
// different release threshold and can run long after the warning clears.
pub fn note(
    on: bool,
    now: f64,
    since: Option<f64>,
    said: bool,
    changed: bool,
) -> (Option<f64>, bool, f64) {
    let start = if !on {
        None
    } else if changed {
        Some(now)
    } else {
        Some(since.unwrap_or(now))
    };
    (start, said && !changed, start.map_or(0., |t| now - t))
}

#[test]
fn setting_change_resets_warning_clock() {
    assert_eq!(
        note(true, 300., Some(10.), true, true),
        (Some(300.), false, 0.)
    );
    assert_eq!(
        note(true, 300., Some(10.), false, false),
        (Some(10.), false, 290.)
    );
    assert_eq!(note(false, 300., Some(10.), true, false), (None, true, 0.));
}

impl Gate {
    /// Gate background work after consecutive checks, keep it closed until
    /// below the exit threshold, relax it if pressure persists too long.
    pub fn step(
        &mut self,
        p: &Policy,
        limit: f64,
        total: f64,
        effective: f64,
        now: f64,
    ) -> (bool, bool) {
        if limit == 0. {
            *self = Self::default();
            return (false, false);
        }
        self.n = if total >= effective {
            self.n.saturating_add(1)
        } else {
            0
        };
        if self.since.is_none() && self.n >= p.enter_n {
            self.since = Some(now);
        } else if self.since.is_some() && total < p.leave_frac * effective {
            self.since = None;
        }
        (
            self.since.is_some(),
            self.since.is_some_and(|t| now - t >= p.relax_s),
        )
    }

    /// The elapsed-pressure clock and the admission gate have different
    /// release thresholds. The burst stop needs both elapsed and current load.
    pub fn pressure(
        &mut self,
        p: &Policy,
        limit: f64,
        total: f64,
        raw: f64,
        now: f64,
        mut over_since: Option<f64>,
    ) -> Pressure {
        let floor = limit != 0. && raw < p.floor_mb;
        let effective = if floor { p.floor_mb } else { raw };
        let over = limit != 0. && total >= effective;
        if over {
            over_since.get_or_insert(now);
        } else if limit == 0. || total < 0.9 * effective {
            over_since = None;
        }
        let elapsed = over_since.map_or(0., |t| now - t);
        Pressure {
            floor,
            effective,
            over_since,
            elapsed,
            gate: self.step(p, limit, total, effective, now),
            stop_burst: over && elapsed >= p.hard_hold_s,
        }
    }
}

impl Policy {
    /// The player's "too low" note: said after low_s over the limit, kept until the gate opens (since: None).
    pub fn warning(&self, said: bool, since: Option<f64>, elapsed: f64) -> bool {
        elapsed >= self.low_s || (said && since.is_some())
    }
    pub fn share(&self, effective: f64, processes: usize) -> f64 {
        self.shed_share * effective / processes.max(1) as f64
    }
}

#[derive(Default)]
struct Row {
    n: usize,
    largest: f64,
    sum: f64,
    correction: f64,
}

impl Row {
    fn add(&mut self, mb: f64, compensated: bool) {
        if self.n == 0 || mb > self.largest {
            self.largest = mb;
        }
        // CPython 3.12+ uses Neumaier compensation in sum(float).
        let next = self.sum + mb;
        if compensated {
            self.correction += if self.sum.abs() >= mb.abs() {
                (self.sum - next) + mb
            } else {
                (mb - next) + self.sum
            };
        }
        self.sum = next;
        self.n += 1;
    }
    fn total(&self) -> f64 {
        if self.correction != 0. && self.correction.is_finite() {
            self.sum + self.correction
        } else {
            self.sum
        }
    }
}

/// First sampled pool gets a PID. Base and burst executors with the same
/// name share a row. Keep input order for all sums and stable sort ties.
pub struct Report {
    seen: BTreeSet<i64>,
    main: Option<Row>,
    pools: BTreeMap<String, Row>,
    compensated: bool,
}

impl Report {
    pub fn new(me: i64, mb: Option<f64>, compensated: bool) -> Self {
        let mut seen = BTreeSet::new();
        let main = mb.map(|v| {
            seen.insert(me);
            let mut row = Row::default();
            row.add(v, compensated);
            row
        });
        Self {
            seen,
            main,
            pools: BTreeMap::new(),
            compensated,
        }
    }

    pub fn unseen(&self, pid: i64) -> bool {
        !self.seen.contains(&pid)
    }

    pub fn record(&mut self, name: String, pids: Vec<i64>, values: Vec<f64>) {
        self.seen.extend(pids);
        if values.is_empty() {
            return;
        }
        let row = self.pools.entry(name).or_default();
        for mb in values {
            row.add(mb, self.compensated);
        }
    }

    pub fn finish(self, other: impl IntoIterator<Item = f64>) -> String {
        let mut rows = Vec::with_capacity(self.pools.len() + 2);
        if let Some(main) = self.main {
            rows.push(("main".to_owned(), main));
        }
        rows.extend(self.pools);
        let mut rest = Row::default();
        for mb in other {
            rest.add(mb, self.compensated);
        }
        if rest.n > 0 {
            rows.push(("other".to_owned(), rest));
        }
        rows.sort_by(|a, b| {
            b.1.total()
                .partial_cmp(&a.1.total())
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut text = String::new();
        for (i, (name, row)) in rows.into_iter().enumerate() {
            if i != 0 {
                text.push_str(", ");
            }
            if row.n == 1 {
                write!(text, "{name} {:.0}", row.largest).unwrap();
            } else {
                write!(
                    text,
                    "{name} {} x {:.0} max = {:.0}",
                    row.n,
                    row.largest,
                    row.total()
                )
                .unwrap();
            }
        }
        text
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const P: Policy = Policy {
        enter_n: 2,
        leave_frac: 0.97,
        relax_s: 180.,
        floor_mb: 3072.,
        hard_hold_s: 20.,
        low_s: 180.,
        shed_share: 1.25,
    };
    #[test]
    fn holds_have_distinct_release_thresholds() {
        let mut g = Gate::default();
        let observe =
            |g: &mut Gate, total, now, since| g.pressure(&P, 4000., total, 4000., now, since);
        let a = observe(&mut g, 4000., 0., None);
        assert_eq!(a.gate, (false, false));
        let b = observe(&mut g, 4000., 20., a.over_since);
        assert!(b.stop_burst);
        assert_eq!(b.gate, (true, false));
        let c = observe(&mut g, 3880., 200., b.over_since);
        assert_eq!(c.gate, (true, true));
        assert!(!c.stop_burst);
        let d = observe(&mut g, 3600., 201., c.over_since);
        assert_eq!(d.gate, (false, false));
        assert_eq!(d.elapsed, 201.);
        assert_eq!(observe(&mut g, 3599., 202., d.over_since).over_since, None);
    }
    #[test]
    fn floor_and_disabling() {
        let mut g = Gate::default();
        let s = g.pressure(&P, 3200., 2000., 1000., 200., Some(1.));
        assert!(s.floor);
        assert_eq!(s.effective, 3072.);
        assert_eq!(P.share(s.effective, 0), 3840.);
        assert_eq!(
            g.pressure(&P, 0., 9999., 0., 201., Some(1.)).over_since,
            None
        );
    }
    #[test]
    fn ordered_ties_and_shared_pool_names() {
        let mut r = Report::new(1, Some(300.), true);
        assert!(!r.unseen(1));
        r.record("gone".into(), vec![10], vec![]);
        r.record("z".into(), vec![11], vec![300.]);
        r.record("a".into(), vec![12], vec![99.5]);
        r.record("a".into(), vec![13], vec![200.5]);
        assert!(!r.unseen(12));
        assert_eq!(
            r.finish([300.]),
            "main 300, a 2 x 200 max = 300, z 300, other 300"
        );
    }
}
