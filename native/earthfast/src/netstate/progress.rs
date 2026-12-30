//! Download progress for the loading line. Each process owns one little-endian
//! record in the shared block. Slots are best effort, not a synchronization
//! primitive. Readers may see part of an update from another process.
use std::collections::VecDeque;

pub const SLOTS: usize = 96;
pub const SIZE: usize = 44;
pub const STALE: f64 = 120.;
pub const RATE: f64 = 4.;
pub const IDLE: f64 = 5.;

fn long(row: &[u8], offset: usize) -> i64 {
    i64::from_le_bytes(row[offset..offset + 8].try_into().unwrap())
}
fn int(row: &[u8], offset: usize) -> i32 {
    i32::from_le_bytes(row[offset..offset + 4].try_into().unwrap())
}

/// Prefer our own record even after seeing an earlier free or stale slot.
/// A short buffer before the end of the search cannot establish ownership.
pub fn claim(block: &[u8], pid: i64, now: f64) -> Option<(usize, bool)> {
    let mut first = None;
    for i in 0..SLOTS {
        let row = block.get(i * SIZE..(i + 1) * SIZE)?;
        let owner = long(row, 0);
        if owner == pid {
            return Some((i, false));
        }
        if first.is_none() {
            let last = f64::from_bits(long(row, 24) as u64);
            if owner == 0 || (long(row, 8) <= 0 && now - last > STALE) {
                first = Some((i, true));
            }
        }
    }
    first
}

#[derive(Default)]
struct Counts {
    active: i64,
    waiting: i64,
}

/// Keep insertion order. An idle host that returns joins at the back of the
/// tie order. The number of hosts is bounded by concurrent requests.
#[derive(Default)]
pub struct Activity {
    active: i64,
    bytes: i128,
    waiting: i64,
    hosts: Vec<(String, Counts)>,
}

impl Activity {
    pub fn begin(&mut self, host: Option<&str>) {
        self.active += 1;
        if let Some(name) = host.filter(|s| !s.is_empty()) {
            self.update(name, 1, 0);
        }
    }

    pub fn end(&mut self, bytes: i128, host: Option<&str>) {
        self.active = (self.active - 1).max(0);
        self.bytes = self.bytes.saturating_add(bytes);
        if let Some(name) = host.filter(|s| !s.is_empty()) {
            self.update(name, -1, 0);
        }
    }

    pub fn wait(&mut self, host: &str, on: bool) {
        let change = if on { 1 } else { -1 };
        self.waiting = (self.waiting + change).max(0);
        self.update(host, 0, change);
    }

    fn update(&mut self, name: &str, active: i64, waiting: i64) {
        if let Some(i) = self.hosts.iter().position(|(h, _)| h == name) {
            let counts = &mut self.hosts[i].1;
            counts.active = (counts.active + active).max(0);
            counts.waiting = (counts.waiting + waiting).max(0);
            if counts.active == 0 && counts.waiting == 0 {
                self.hosts.remove(i);
            }
        } else if active > 0 || waiting > 0 {
            self.hosts
                .push((name.to_owned(), Counts { active, waiting }));
        }
    }

    pub fn top(&self) -> Option<(&str, i64)> {
        let mut best = None;
        let mut count = 0;
        for (host, c) in &self.hosts {
            let n = c.active + c.waiting;
            if n > count {
                count = n;
                best = Some((host.as_str(), n));
            }
        }
        best
    }

    /// Same packed fields as Python's <qqqdiii, without native alignment.
    /// struct.pack_into clears the destination first. On overflow the prefix
    /// is already written and the failed field and remaining bytes stay zero.
    pub fn record(&self, pid: i64, now: f64, index: i32, count: i64) -> [u8; SIZE] {
        let mut row = [0; SIZE];
        row[..8].copy_from_slice(&pid.to_le_bytes());
        row[8..16].copy_from_slice(&self.active.to_le_bytes());
        let Ok(bytes) = i64::try_from(self.bytes) else {
            return row;
        };
        row[16..24].copy_from_slice(&bytes.to_le_bytes());
        row[24..32].copy_from_slice(&now.to_le_bytes());
        row[32..36].copy_from_slice(&index.to_le_bytes());
        let Ok(count) = i32::try_from(count) else {
            return row;
        };
        row[36..40].copy_from_slice(&count.to_le_bytes());
        row[40..].copy_from_slice(
            &i32::try_from(self.waiting)
                .unwrap_or_default()
                .to_le_bytes(),
        );
        row
    }
}

/// Clamp each slot before summing. Even 96 full i64 counters fit in i128.
/// Host indexes are untrusted and may be sparse. Never size by the index.
pub fn snapshot(block: &[u8], detail: bool) -> (i128, i128, Option<i32>, i64) {
    let Some(rows) = block.get(..SLOTS * SIZE) else {
        return (0, 0, None, 0);
    };
    let (mut active, mut bytes, mut waiting) = (0, 0, 0);
    let mut hosts = Vec::<(i32, i64)>::new();
    for row in rows.chunks_exact(SIZE) {
        if long(row, 0) == 0 {
            continue;
        }
        active += i128::from(long(row, 8).max(0));
        bytes += i128::from(long(row, 16).max(0));
        if detail {
            waiting += i64::from(int(row, 40).max(0));
            let (index, n) = (int(row, 32), i64::from(int(row, 36)));
            if index >= 0 && n > 0 {
                if let Some((_, count)) = hosts.iter_mut().find(|(i, _)| *i == index) {
                    *count += n;
                } else {
                    hosts.push((index, n));
                }
            }
        }
    }
    // min_by_key returns the first maximum on a tie when the key is negated.
    let top = hosts.into_iter().min_by_key(|&(_, n)| -n).map(|(i, _)| i);
    (active, bytes, top, waiting)
}

#[derive(Default)]
pub struct Meter {
    base: Option<i128>,
    idle_since: Option<f64>,
    samples: VecDeque<(f64, i128)>,
}

impl Meter {
    pub fn read(&mut self, now: f64, active: i128, bytes: i128) -> (i128, f64, f64) {
        if active > 0 {
            if self
                .idle_since
                .take()
                .is_some_and(|start| now - start >= IDLE)
            {
                self.base = Some(bytes);
            }
        } else {
            self.idle_since.get_or_insert(now);
        }
        let base = *self.base.get_or_insert(bytes);
        self.samples.push_back((now, bytes));
        // Keep one sample spanning the rate window and always the last pair.
        while self.samples.len() > 2 && now - self.samples[1].0 >= RATE {
            self.samples.pop_front();
        }
        let (then, before) = self.samples[0];
        let elapsed = now - then;
        let mb = bytes.saturating_sub(base) as f64 / 1e6;
        let rate = if elapsed >= 0.5 {
            bytes.saturating_sub(before) as f64 / 1e6 / elapsed
        } else {
            0.
        };
        (active, mb.max(0.), rate.max(0.))
    }
}

#[cfg(test)]
mod tests;
