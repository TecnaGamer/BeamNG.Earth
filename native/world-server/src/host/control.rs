//! The warm-ahead board is a single coalescing slot, written in scheduler
//! order. A process killed while polling the file holds no shared lock.
use std::{
    fs,
    io::{self, Write},
    path::Path,
    time::{Duration, UNIX_EPOCH},
};

pub fn thread_range(cpus: usize, cap: usize) -> (usize, usize) {
    let max = (cpus / 2).max(2);
    let high = if cap > 0 { max.min(cap) } else { max };
    (high.min(2), high)
}

pub struct Latest<T> {
    pub item: Option<T>,
    sequence: u64,
}
impl<T> Default for Latest<T> {
    fn default() -> Self {
        Self::new()
    }
}

impl<T> Latest<T> {
    pub fn new() -> Self {
        Self {
            item: None,
            sequence: 0,
        }
    }
    /// Only the transition to a pending item schedules a new writer.
    pub fn offer(&mut self, item: T) -> bool {
        self.item.replace(item).is_none()
    }
    pub fn take(&mut self) -> (u64, Option<T>) {
        self.sequence += 1;
        (self.sequence, self.item.take())
    }
}

/// Match the on-disk separators, field order, and the server's exact
/// shortest-decimal routine. No JSON DOM or per-cell strings are needed.
pub struct Record {
    pub aid: Option<i64>,
    pub lat: f64,
    pub lon: f64,
    pub keys: Vec<(i64, i64, i64)>,
    pub read_only: bool,
}
impl Record {
    pub fn encode(&self, sequence: u64, float: fn(&mut Vec<u8>, f64)) -> Vec<u8> {
        let mut out = Vec::with_capacity(128 + 24 * self.keys.len());
        write!(out, r#"{{"seq": {sequence}, "aid": "#).unwrap();
        match self.aid {
            Some(id) => write!(out, "{id}").unwrap(),
            None => out.extend_from_slice(b"null"),
        }
        out.extend_from_slice(br#", "lat": "#);
        float(&mut out, self.lat);
        out.extend_from_slice(br#", "lon": "#);
        float(&mut out, self.lon);
        out.extend_from_slice(br#", "keys": ["#);
        for (i, (z, x, y)) in self.keys.iter().enumerate() {
            if i > 0 {
                out.extend_from_slice(b", ");
            }
            write!(out, "[{z}, {x}, {y}]").unwrap();
        }
        write!(out, r#"], "readOnly": {}}}"#, self.read_only).unwrap();
        out
    }
}

pub fn publish(path: &Path, sequence: u64, bytes: &[u8]) {
    let mut temp = path.as_os_str().to_owned();
    temp.push(format!(".{sequence}.tmp"));
    // A Windows reader may briefly hold the old file open. Losing a
    // prefetch hint after all five attempts is safe, losing an old file isn't.
    for attempt in 1..=5 {
        if fs::write(&temp, bytes)
            .and_then(|_| fs::rename(&temp, path))
            .is_ok()
        {
            return;
        }
        std::thread::sleep(Duration::from_millis(5 * attempt));
    }
    let _ = fs::remove_file(temp);
}

pub type Mark = (i128, u64);
pub fn mark(path: &Path) -> io::Result<Mark> {
    let metadata = fs::metadata(path)?;
    let nanos = match metadata.modified()?.duration_since(UNIX_EPOCH) {
        Ok(t) => t.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    };
    Ok((nanos, metadata.len()))
}

/// Read a cached plan, otherwise plan only in the producing lane when
/// another process is not already doing so. A failed probe is best effort.
pub fn available<E>(
    read_only: bool,
    has: impl FnOnce() -> Result<bool, E>,
    busy: impl FnOnce() -> Result<bool, E>,
) -> Result<bool, E> {
    Ok(has()? || (!read_only && !busy()?))
}

pub struct Class {
    pub name: String,
    pub done: u64,
    pub failed: u64,
    pub dropped: u64,
    pub refused: u64,
    pub late: Option<(f64, f64, f64, u64)>,
    pub wait: Option<f64>,
}

pub fn summary(target: u64, base: Option<f64>, pressure: f64, classes: Vec<Class>) -> String {
    use std::fmt::Write;
    let base = base.map_or_else(|| "-".to_owned(), |ms| format!("{ms:.1} ms"));
    let mut out =
        format!("v2 sched: target {target} (frame base {base}, cpu pressure {pressure:.0} %)");
    for c in classes {
        write!(out, "; {} {} done", c.name, c.done).unwrap();
        if let Some((p50, p95, max, missed)) = c.late {
            write!(
                out,
                ", late p50 {p50:.2} / p95 {p95:.2} / max {max:.2} s ({missed} past)"
            )
            .unwrap();
        }
        if let Some(wait) = c.wait {
            write!(out, ", wait p95 {wait:.2} s").unwrap();
        }
        write!(
            out,
            ", {} failed, {} dropped, {} refused",
            c.failed, c.dropped, c.refused
        )
        .unwrap();
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_job_consumes_the_latest_offer() {
        let mut slot = Latest::new();
        assert!(slot.offer(1));
        assert!(!slot.offer(2));
        assert_eq!(slot.take(), (1, Some(2)));
        assert!(slot.offer(3));
        assert_eq!(slot.take(), (2, Some(3)));
    }
    #[test]
    fn published_hints_keep_order_and_exact_spaces() {
        let r = Record {
            aid: None,
            lat: 1.25,
            lon: -0.,
            keys: vec![(12, 54, 3), (12, 55, 3)],
            read_only: true,
        };
        let buf = r.encode(8, |out, x| write!(out, "{x:?}").unwrap());
        assert_eq!(buf,br#"{"seq": 8, "aid": null, "lat": 1.25, "lon": -0.0, "keys": [[12, 54, 3], [12, 55, 3]], "readOnly": true}"#);
    }
    #[test]
    fn read_only_never_checks_busy() {
        assert_eq!(
            available(true, || Ok::<_, ()>(false), || panic!()),
            Ok(false)
        );
        assert_eq!(
            available(false, || Ok::<_, ()>(true), || panic!()),
            Ok(true)
        );
        assert_eq!(
            available(false, || Ok::<_, ()>(false), || Ok(true)),
            Ok(false)
        );
    }
    #[test]
    fn caps_can_go_below_the_default_minimum() {
        assert_eq!(thread_range(1, 0), (2, 2));
        assert_eq!(thread_range(15, 1), (1, 1));
        assert_eq!(thread_range(15, 80), (2, 7));
    }
}
