//! CPU class evidence and the start decision. The caller owns all I/O.
//! Any incomplete, overlapping or malformed evidence prevents class-aware placement.
use std::collections::{HashMap, HashSet};
pub type Id = i64;
pub type Groups = Vec<Vec<Id>>;
pub type Record = (u16, u64, u8);
pub type Values = Vec<(Id, f64)>;

fn decimal(text: &str, digits: usize) -> Option<Id> {
    if text.is_empty()
        || text.len() > digits
        || (text.len() > 1 && text.starts_with('0'))
        || !text.bytes().all(|b| b.is_ascii_digit())
    {
        return None;
    }
    text.parse().ok()
}

/// Kernel lists use a single LF and one item per maximal run.
pub fn cpu_list(text: &str, limit: Id) -> Option<Vec<Id>> {
    let body = text.strip_suffix('\n')?;
    let mut out = Vec::new();
    if body.is_empty() {
        return Some(out);
    }
    let mut last = -2;
    for run in body.split(',') {
        let (lo, hi) = if let Some((a, b)) = run.split_once('-') {
            let (lo, hi) = (decimal(a, 5)?, decimal(b, 5)?);
            if hi <= lo {
                return None;
            }
            (lo, hi)
        } else {
            let c = decimal(run, 5)?;
            (c, c)
        };
        if lo <= last + 1 || hi >= limit {
            return None;
        }
        out.extend(lo..=hi);
        last = hi;
    }
    Some(out)
}
pub fn capacity(text: &str, scale: Id) -> Option<Id> {
    decimal(text.strip_suffix('\n')?, 4).filter(|v| (1..=scale).contains(v))
}

/// Validate disjointness *before* clipping the PMUs to the usable set.
/// A present but ambiguous PMU source cannot fall back to capacity numbers.
pub fn pmu(groups: &[Vec<Id>], wanted: &HashSet<Id>) -> bool {
    let mut all = HashSet::new();
    let mut active = 0;
    for (i, group) in groups.iter().enumerate() {
        let mut seen = false;
        for &cpu in group {
            if !all.insert(cpu) {
                return false;
            }
            seen |= wanted.contains(&cpu);
        }
        if i == 0 && !seen {
            return false;
        }
        active += usize::from(seen);
    }
    active >= 2 && wanted.is_subset(&all)
}
pub fn refine(worth: &mut [(Id, f64)], nums: &HashMap<Id, Id>, ceiling: f64) {
    let mut low_fast = Id::MAX;
    let mut high_slow = 0;
    let mut top = 0;
    for &(cpu, w) in worth.iter() {
        let Some(&n) = nums.get(&cpu) else {
            return;
        };
        top = top.max(n);
        if w < 1. {
            high_slow = high_slow.max(n);
        } else {
            low_fast = low_fast.min(n);
        }
    }
    if high_slow < low_fast {
        for (cpu, w) in worth {
            if *w < 1. {
                *w = (nums[cpu] as f64 / top as f64).min(ceiling);
            }
        }
    }
}

/// Capacities are kernel-scale integers. Exact numerator/denominator
/// comparisons also keep fractional values exactly on a tier boundary.
#[derive(Clone, Copy)]
pub struct Ratio(pub u64, pub u64);
impl Ratio {
    fn scaled_cmp(self, scale: u64, rhs: Ratio, factor: u64) -> std::cmp::Ordering {
        let a = self.0 as u128 * rhs.1 as u128;
        let b = rhs.0 as u128 * self.1 as u128;
        match (a.checked_mul(scale as u128), b.checked_mul(factor as u128)) {
            (Some(x), Some(y)) => x.cmp(&y),
            // Compare the integer quotients first, then the small remainders.
            _ => {
                let (scale, factor) = (scale as u128, factor as u128);
                (a / factor)
                    .cmp(&(b / scale))
                    .then_with(|| ((a % factor) * scale).cmp(&((b % scale) * factor)))
            }
        }
    }
    fn cmp(self, rhs: Ratio) -> std::cmp::Ordering {
        self.scaled_cmp(1, rhs, 1)
    }
}
pub fn tiers(values: &[Ratio], scale: u64, spread: u64, gap: u64) -> (Vec<bool>, &'static str) {
    let unclear = (Vec::new(), "cpu_capacity unclear");
    let Some(&hi) = values.iter().max_by(|a, b| a.cmp(**b)) else {
        return unclear;
    };
    let lo = *values.iter().min_by(|a, b| a.cmp(**b)).unwrap();
    if !hi.scaled_cmp(100, lo, spread).is_gt() {
        return (Vec::new(), "one class");
    }
    if !hi.cmp(Ratio(scale, 1)).is_eq() {
        return (Vec::new(), "cpu_capacity: no top-tier CPU in the set");
    }
    let mut low_fast = hi;
    let mut high_slow = lo;
    let mut classes = Vec::with_capacity(values.len());
    for &v in values {
        let fast = !v.scaled_cmp(spread, hi, 100).is_lt();
        let slow = !v.scaled_cmp(100, lo, spread).is_gt();
        if fast == slow {
            return unclear;
        }
        if fast && v.cmp(low_fast).is_lt() {
            low_fast = v;
        }
        if slow && v.cmp(high_slow).is_gt() {
            high_slow = v;
        }
        classes.push(fast);
    }
    if low_fast.scaled_cmp(100, high_slow, gap).is_lt() {
        return unclear;
    }
    (classes, "cpu_capacity")
}

/// RelationProcessorCore records have one GROUP_AFFINITY. Reject short
/// headers, trailing bytes, other relationships and padding in any record.
pub fn records(buf: &[u8], ptr: usize) -> Vec<Record> {
    if !matches!(ptr, 4 | 8) {
        return Vec::new();
    }
    let size = 40 + ptr;
    if !buf.len().is_multiple_of(size) {
        return Vec::new();
    }
    let mut out = Vec::with_capacity(buf.len() / size);
    for r in buf.chunks_exact(size) {
        if r[..4] != [0; 4] || r[4..8] != (size as u32).to_le_bytes() || r[30..32] != [1, 0] {
            return Vec::new();
        }
        let mut bytes = [0; 8];
        bytes[..ptr].copy_from_slice(&r[32..32 + ptr]);
        let mask = u64::from_le_bytes(bytes);
        if mask == 0 {
            return Vec::new();
        }
        out.push((u16::from_le_bytes([r[32 + ptr], r[33 + ptr]]), mask, r[9]));
    }
    out
}
pub fn bits(mut mask: u64) -> impl Iterator<Item = Id> {
    std::iter::from_fn(move || {
        if mask == 0 {
            return None;
        }
        let bit = mask.trailing_zeros();
        mask &= mask - 1;
        Some(bit as Id)
    })
}
pub fn masks(masks: &[u64], usable: Option<&HashSet<Id>>) -> Groups {
    let mut rows: Groups = masks
        .iter()
        .map(|&mask| {
            bits(mask)
                .filter(|c| usable.is_none_or(|u| u.contains(c)))
                .collect()
        })
        .filter(|v: &Vec<_>| !v.is_empty())
        .collect();
    rows.sort_by_key(|v| v[0]);
    rows
}
pub fn windows(recs: &[Record], slow: f64) -> (Values, &'static str) {
    if recs.iter().any(|r| r.0 != 0) {
        return (vec![], "several processor groups");
    }
    let mut seen = 0;
    let mut top = 0;
    let mut lowest = u8::MAX;
    for &(_, mask, eff) in recs {
        if seen & mask != 0 {
            return (vec![], "EfficiencyClass unclear");
        }
        seen |= mask;
        if mask != 0 {
            top = top.max(eff);
            lowest = lowest.min(eff);
        }
    }
    if top <= lowest {
        return (vec![], "one class");
    }
    let mut out = Vec::new();
    for &(_, mask, eff) in recs {
        out.extend(bits(mask).map(|cpu| (cpu, if eff == top { 1. } else { slow })));
    }
    (out, "EfficiencyClass")
}

pub fn caps(
    groups: &Groups,
    values: &HashMap<Id, f64>,
    labels: Option<&HashMap<Id, String>>,
    query: Option<&[u64]>,
) -> (Option<Vec<f64>>, &'static str) {
    if values.is_empty() {
        return (None, "");
    }
    if let Some(query) = query {
        let here = groups.iter().flatten().copied().collect();
        let actual: HashSet<_> = masks(query, Some(&here)).into_iter().collect();
        let legacy: HashSet<_> = groups
            .iter()
            .cloned()
            .map(|mut row| {
                row.sort_unstable();
                row.dedup();
                row
            })
            .collect();
        if actual != legacy {
            return (None, ": core groupings of the two Windows queries differ");
        }
    }
    let mut out = Vec::with_capacity(groups.len());
    for row in groups {
        if row.iter().any(|cpu| !values.contains_key(cpu)) {
            return (None, " incomplete");
        }
        if row.is_empty()
            || row[1..].iter().any(|cpu| {
                values[cpu] != values[&row[0]]
                    || labels.is_some_and(|labels| labels.get(cpu) != labels.get(&row[0]))
            })
        {
            return (None, ": hyperthread siblings differ");
        }
        out.push(values[&row[0]]);
    }
    if !out.is_empty() && !out.iter().any(|&v| v >= 1.) {
        return (None, ": no fast core in the CPU set");
    }
    (out.iter().any(|&v| v < 1.).then_some(out), "")
}
pub fn partitions(groups: &Groups, cpus: &HashSet<Id>) -> bool {
    let mut remaining = cpus.clone();
    groups.iter().flatten().all(|c| remaining.remove(c)) && remaining.is_empty()
}
pub fn topology_problem(
    windows: bool,
    clear: Option<bool>,
    valid: bool,
    tasks: Option<Id>,
    unread: bool,
    unknown: bool,
    whole: bool,
) -> Option<String> {
    if windows {
        if clear != Some(true) {
            return Some("CPU Sets unreadable: one class".into());
        }
        if !valid {
            return Some("core topology query malformed: one class".into());
        }
    } else {
        match tasks {
            Some(1) => {}
            None | Some(0) => return Some("threads unreadable: one class".into()),
            Some(n) => return Some(format!("{n} threads: one class")),
        }
        if unread {
            return Some("core topology unreadable: one class".into());
        }
        if unknown {
            return Some("core topology unknown (-1): one class".into());
        }
    }
    (!whole).then(|| "core topology does not cover the CPU set: one class".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn lists() {
        assert_eq!(cpu_list("0-1,4\n", 8192), Some(vec![0, 1, 4]));
        for bad in ["0,1\n", "4-4\n", "0,02\n", "0\r\n", "1024", "8192\n"] {
            assert!(cpu_list(bad, 8192).is_none());
        }
        assert!(!pmu(&[vec![1, 8], vec![2, 8]], &HashSet::from([1, 2])));
        assert_eq!(capacity("1024\n", 1024), Some(1024));
        assert!(capacity("1025\n", 1024).is_none());
    }
    #[test]
    fn exact_tiers() {
        let top = Ratio(1024, 1);
        assert_eq!(
            tiers(&[top, Ratio(10240, 11)], 1024, 110, 125).1,
            "one class"
        );
        assert_eq!(
            tiers(&[top, Ratio(1000, 1), Ratio(800, 1)], 1024, 110, 125).0,
            [true, true, false]
        );
        assert_eq!(
            tiers(&[top, Ratio(1000, 1), Ratio(801, 1)], 1024, 110, 125).1,
            "cpu_capacity unclear"
        );
    }
    #[test]
    fn windows_records() {
        let mut data = [0; 48];
        data[4] = 48;
        data[9] = 4;
        data[30] = 1;
        data[39] = 128;
        assert_eq!(records(&data, 8), [(0, 1 << 63, 4)]);
        assert!(records(&data[..47], 8).is_empty());
        assert_eq!(
            windows(&[(0, 1, 1), (0, 3, 0)], 0.6).1,
            "EfficiencyClass unclear"
        );
    }
    #[test]
    fn evidence() {
        let groups = vec![vec![0, 1], vec![2]];
        assert!(partitions(&groups, &HashSet::from([0, 1, 2])));
        let map = HashMap::from([(0, 1.), (1, 0.6), (2, 0.6)]);
        assert_eq!(
            caps(&groups, &map, None, None).1,
            ": hyperthread siblings differ"
        );
        assert_eq!(
            topology_problem(false, None, true, Some(2), true, true, false).unwrap(),
            "2 threads: one class"
        );
    }
}
