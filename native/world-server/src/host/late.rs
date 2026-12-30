//! Decisions for rebuilding incomplete road tiles and cell plans in the
//! background. The engine supplies a clock, an ordered queue and callbacks.
use std::cmp::Ordering;

/// Tuple ordering breaks equal-distance ties. Cells ("c") sort before tiles ("g").
#[derive(Clone, Copy, Eq, PartialEq, Ord, PartialOrd, Debug)]
pub enum Key {
    Cell(i64, i64, i64),
    Tile(i64, i64),
}
impl Key {
    pub fn distance(self, metres: f64, bias: f64) -> f64 {
        metres
            - if matches!(self, Key::Cell(..)) {
                bias
            } else {
                0.
            }
    }
    pub fn name(self) -> String {
        match self {
            Key::Cell(z, x, y) => format!("cell {z}/{x}/{y}'s plans"),
            Key::Tile(x, y) => format!("road geotile {x}_{y}"),
        }
    }
}

#[derive(Debug, PartialEq)]
pub enum Admission {
    Ignore,
    Append,
    ReplaceFarthest,
}
pub fn admit(duplicate: bool, len: usize, limit: usize) -> Admission {
    if duplicate || limit == 0 {
        Admission::Ignore
    } else if len >= limit {
        Admission::ReplaceFarthest
    } else {
        Admission::Append
    }
}

pub fn scan_due(now: f64, previous: f64, interval: f64) -> bool {
    now - previous >= interval
}

pub fn default_workers(cores: Option<usize>) -> usize {
    if cores.unwrap_or(4) >= 12 {
        2
    } else {
        1
    }
}

pub struct Entry<T> {
    pub key: Key,
    pub distance: f64,
    pub value: T,
}
impl<T> Entry<T> {
    fn compare(&self, other: &Self) -> Ordering {
        self.distance
            .partial_cmp(&other.distance)
            .map(|order| order.then_with(|| self.key.cmp(&other.key)))
            .unwrap_or(Ordering::Equal)
    }
}

pub fn farthest<T>(rows: Vec<Entry<T>>) -> Option<T> {
    rows.into_iter()
        .reduce(|a, b| {
            if a.compare(&b) == Ordering::Less {
                b
            } else {
                a
            }
        })
        .map(|e| e.value)
}

/// Before the first focus update every distance is zero. Only the
/// lexicographically first eligible key matters, so no sort is needed.
pub fn unfocused<T, E>(
    rows: Vec<Entry<T>>,
    mut eligible: impl FnMut(&T) -> Result<bool, E>,
) -> Result<Option<T>, E> {
    let mut best: Option<Entry<T>> = None;
    for row in rows {
        if best.as_ref().is_none_or(|old| row.key < old.key) && eligible(&row.value)? {
            best = Some(row);
        }
    }
    Ok(best.map(|row| row.value))
}

/// The player's focus may move during a scan. Rank from the first sample,
/// then recheck visibility in that order even after finding the winner.
pub fn pick<T, E>(
    mut rows: Vec<Entry<T>>,
    far: f64,
    mut refresh: impl FnMut(Key, f64, &T) -> Result<f64, E>,
    mut remove: impl FnMut(&T) -> Result<(), E>,
    mut eligible: impl FnMut(&T) -> Result<bool, E>,
) -> Result<Option<T>, E> {
    // An unordered focus sample must not violate sort_by's total-order
    // requirement. Keep it in insertion order relative to its neighbours.
    if rows.iter().any(|r| r.distance.is_nan()) {
        for run in rows.split_mut(|r| r.distance.is_nan()) {
            run.sort_unstable_by(Entry::compare);
        }
    } else {
        rows.sort_unstable_by(Entry::compare);
    }
    let mut best = None;
    for row in rows {
        if refresh(row.key, row.distance, &row.value)? > far {
            remove(&row.value)?;
        } else if best.is_none() && eligible(&row.value)? {
            best = Some(row.value);
        }
    }
    Ok(best)
}

#[derive(Debug, PartialEq)]
pub enum Change {
    Wait(f64),
    Cached,
    Keep,
    GiveUp,
    Retry(usize, f64),
}
#[derive(Clone, Copy)]
pub enum ResultKind {
    Waiting,
    Cached,
    Built(Option<bool>),
}
pub fn finish(status: ResultKind, tries: usize, limit: usize, wait: f64, retry: f64) -> Change {
    match status {
        ResultKind::Waiting => Change::Wait(wait),
        ResultKind::Cached => Change::Cached,
        ResultKind::Built(None) => Change::Wait(retry),
        ResultKind::Built(Some(true)) => Change::Keep,
        ResultKind::Built(Some(false)) if tries + 1 >= limit => Change::GiveUp,
        ResultKind::Built(Some(false)) => Change::Retry(tries + 1, retry * (tries + 1) as f64),
    }
}

/// Skip unavailable coverage and completed or failed reads. A request goes
/// out only for cells that have not yet entered the prefetch queue.
pub fn ready<T, E>(
    cells: impl IntoIterator<Item = Result<T, E>>,
    mut wanted: impl FnMut(&T) -> Result<bool, E>,
    mut on_disk: impl FnMut(&T) -> Result<bool, E>,
    mut state: impl FnMut(&T) -> Result<Option<String>, E>,
    prefetch: impl FnOnce(Vec<T>) -> Result<(), E>,
) -> Result<bool, E> {
    let mut ready = true;
    let mut todo = Vec::new();
    for cell in cells {
        let cell = cell?;
        if !wanted(&cell)? || on_disk(&cell)? {
            continue;
        }
        match state(&cell)?.as_deref() {
            Some("done" | "failed") => continue,
            None => todo.push(cell),
            _ => (),
        }
        ready = false;
    }
    if !todo.is_empty() {
        prefetch(todo)?;
    }
    Ok(ready)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn full_queue_only_evicts_for_new_work() {
        assert_eq!(admit(true, 2, 2), Admission::Ignore);
        assert_eq!(admit(false, 0, 0), Admission::Ignore);
        assert_eq!(admit(false, 1, 2), Admission::Append);
        assert_eq!(admit(false, 2, 2), Admission::ReplaceFarthest);
        assert!(!scan_due(9., 0., 10.));
        assert!(scan_due(10., 0., 10.));
        assert_eq!(default_workers(Some(12)), 2);
        assert_eq!(default_workers(None), 1);
    }
    fn item(k: Key, d: f64) -> Entry<Key> {
        Entry {
            key: k,
            distance: k.distance(d, 10.),
            value: k,
        }
    }
    #[test]
    fn cell_priority_and_ties_are_rechecked_in_rank_order() {
        let a = Key::Tile(1, 2);
        let b = Key::Cell(14, 1, 2);
        let c = Key::Tile(1, 1);
        let mut checked = vec![];
        let mut removed = vec![];
        let best = pick(
            vec![item(a, 5.), item(c, 5.), item(b, 15.)],
            10.,
            |_, _, k| {
                checked.push(*k);
                Ok::<_, ()>(if *k == a { 11. } else { 10. })
            },
            |k| {
                removed.push(*k);
                Ok(())
            },
            |k| Ok(*k != b),
        )
        .unwrap();
        assert_eq!(best, Some(c));
        assert_eq!(
            unfocused(
                vec![item(a, 0.), item(c, 0.), item(b, 0.)],
                |k| Ok::<_, ()>(*k != b)
            ),
            Ok(Some(c))
        );
        assert_eq!(checked, [b, c, a]);
        assert_eq!(removed, [a]);
        assert_eq!(farthest(vec![item(c, 5.), item(a, 5.)]), Some(a));
    }
    #[test]
    fn waits_do_not_consume_build_attempts() {
        let plan = |outcome| finish(outcome, 1, 3, 5., 60.);
        assert_eq!(plan(ResultKind::Waiting), Change::Wait(5.));
        assert_eq!(plan(ResultKind::Built(None)), Change::Wait(60.));
        assert_eq!(plan(ResultKind::Built(Some(false))), Change::Retry(2, 120.));
        assert_eq!(
            finish(ResultKind::Built(Some(false)), 2, 3, 5., 60.),
            Change::GiveUp
        );
        assert_eq!(plan(ResultKind::Built(Some(true))), Change::Keep);
        assert_eq!(plan(ResultKind::Cached), Change::Cached);
    }
    #[test]
    fn only_missing_lidar_is_requested() {
        let mut requests = vec![];
        let ok = ready(
            (0..6).map(Ok::<_, ()>),
            |k| Ok(*k != 0),
            |k| Ok(*k == 1),
            |k| {
                Ok(match k {
                    2 => Some("failed".into()),
                    3 => Some("busy".into()),
                    _ => None,
                })
            },
            |todo| {
                requests = todo;
                Ok(())
            },
        )
        .unwrap();
        assert!(!ok);
        assert_eq!(requests, [4, 5]);
    }
}
