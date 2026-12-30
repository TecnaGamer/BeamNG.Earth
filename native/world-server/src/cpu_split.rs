//! Physical-core placement only. No hardware discovery, affinity changes
//! or process-global state. Input rows are in the snapshot's core order.
use std::collections::HashSet;

pub type Cpu = i64;
pub type Groups = Vec<Vec<Cpu>>;
pub type Set = HashSet<Cpu>;

#[derive(Debug)]
pub enum Invalid {
    Nan,
    Infinite,
    Empty,
}
fn bounded(value: f64) -> Result<usize, Invalid> {
    if value.is_nan() {
        Err(Invalid::Nan)
    } else if value.is_infinite() {
        Err(Invalid::Infinite)
    } else {
        Ok(value as usize)
    }
}
pub fn target(n: usize, share: f64, want: usize) -> Result<usize, Invalid> {
    let automatic = bounded((n as f64 * share).round_ties_even())?;
    Ok((if want > 0 { want } else { automatic }).min(n / 2).max(1))
}

/// Homogeneous machines use the last cores until they have the requested
/// number of widest-core equivalents. Keep at least half for the game.
pub fn by_position(width: &[usize], k: usize) -> Result<Vec<bool>, Invalid> {
    let need = k.saturating_mul(*width.iter().max().ok_or(Invalid::Empty)?);
    let mut n = 0;
    let mut have = 0;
    while n < width.len() / 2 && have < need {
        n += 1;
        have += width[width.len() - n];
    }
    // Historical slice cores[-n:] selects every core for n == 0.
    let first = if n == 0 { 0 } else { width.len() - n };
    Ok((0..width.len()).map(|i| i >= first).collect())
}

/// Incremental non-overlapping partials as in species.rs. Keeping the
/// residuals avoids re-summing all selected cores for each fast candidate.
#[derive(Default)]
struct Worth(Vec<f64>);
impl Worth {
    fn add(&mut self, mut x: f64) {
        let mut keep = 0;
        for i in 0..self.0.len() {
            let mut y = self.0[i];
            if x.abs() < y.abs() {
                std::mem::swap(&mut x, &mut y);
            }
            let high = x + y;
            let low = y - (high - x);
            if low != 0. {
                self.0[keep] = low;
                keep += 1;
            }
            x = high;
        }
        self.0.truncate(keep);
        if x != 0. {
            self.0.push(x);
        }
    }
    fn total(&self) -> f64 {
        let mut parts = self.0.iter().rev().copied();
        let mut high = parts.next().unwrap_or(0.);
        while let Some(y) = parts.next() {
            let prev = high;
            high += y;
            let low = y - (high - prev);
            if low != 0. {
                if parts
                    .next()
                    .is_some_and(|z| z.is_sign_negative() == low.is_sign_negative())
                {
                    let twice = low * 2.;
                    let rounded = high + twice;
                    if rounded - high == twice {
                        high = rounded;
                    }
                }
                break;
            }
        }
        high
    }
}

#[derive(Debug)]
pub struct Plan {
    pub selected: Option<Vec<bool>>,
    pub how: String,
    // The raw fastest class is published only for a hybrid plan.
    pub top: Option<f64>,
}
pub struct Request<'a> {
    pub share: f64,
    pub want: usize,
    pub requested: &'a str,
    pub mode: &'a str,
    pub minimum_fast: usize,
    pub epsilon: f64,
}
pub fn plan(width: &[usize], caps: &[f64], request: Request<'_>) -> Result<Plan, Invalid> {
    let n = width.len();
    if n < 4 {
        return Ok(Plan {
            selected: None,
            how: "too few cores".into(),
            top: None,
        });
    }
    let Request {
        share,
        want,
        requested,
        mode,
        minimum_fast,
        epsilon,
    } = request;
    let k = target(n, share, want)?;
    let single = || {
        Ok(Plan {
            selected: Some(by_position(width, k)?),
            how: "one class".into(),
            top: None,
        })
    };
    if caps.len() != n {
        return single();
    }
    let top = caps
        .iter()
        .copied()
        .reduce(|x, y| if y > x { y } else { x })
        .unwrap();
    let capacity = |i: usize| if top > 0. { caps[i] / top } else { caps[i] };
    let mut fast = Vec::new();
    let mut slow = Vec::new();
    for i in 0..n {
        let cap = capacity(i);
        if cap >= 1. {
            fast.push(i);
        } else if cap < 1. {
            slow.push(i);
        }
    }
    if fast.len() == n {
        return single();
    }
    let explicit = want > 0;
    let spare = fast
        .len()
        .saturating_sub(if explicit { 1 } else { minimum_fast });
    let half = width.iter().sum::<usize>() / 2;
    let need = k.saturating_mul(*width.iter().max().unwrap());
    let mut how = mode.to_string();
    let performance = mode == "performance" && spare > 0;
    let efficient = mode == "efficiency";
    if mode == "performance" && !performance {
        how = format!("performance: no fast core to spare of {}, auto", fast.len());
    }
    // Visit each index at most once. Auto takes a fast core first, then
    // fitting slow cores, and fills any remaining capacity with fast cores.
    fast.reverse();
    slow.reverse();
    let prefix = usize::from(!performance && !efficient && !fast.is_empty());
    let middle = if performance { &[][..] } else { &slow[..] };
    let mut selected = vec![false; n];
    let (mut taken, mut nfast, mut used) = (0, 0, 0);
    let mut worth = Worth::default();
    for &i in fast[..prefix].iter().chain(middle).chain(&fast[prefix..]) {
        let cap = capacity(i);
        let quick = cap >= 1.;
        if explicit || performance {
            if taken >= k {
                break;
            }
        } else if efficient {
            if used >= need {
                break;
            }
        } else if quick && nfast > 0 && worth.total() + epsilon >= k as f64 {
            continue;
        }
        if used + width[i] > half || (quick && nfast >= spare) {
            continue;
        }
        selected[i] = true;
        taken += 1;
        used += width[i];
        nfast += usize::from(quick);
        if !explicit && !performance && !efficient {
            worth.add(cap.min(1.));
        }
    }
    if taken == 0 {
        return Ok(Plan {
            selected: None,
            how: format!("{how}: no core fits"),
            top: Some(top),
        });
    }
    how.push_str(&format!(": {} slow + {nfast} fast cores", taken - nfast));
    let left = fast.len() - nfast;
    if explicit {
        how.push_str(&format!(" (BNGE_SERVER_CORES={requested}"));
        if left < minimum_fast {
            let plural = if left == 1 { "" } else { "s" };
            how.push_str(&format!(
                " leaves the game {left} fast core{plural}; the default keeps {minimum_fast}"
            ));
        }
        how.push(')');
    } else if nfast == 0 && fast.len() <= minimum_fast {
        how.push_str(&format!(
            " (only {} fast cores: the game keeps them)",
            fast.len()
        ));
    }
    Ok(Plan {
        selected: Some(selected),
        how,
        top: Some(top),
    })
}

/// Keep the topology accepted at startup only if it covers every requested
/// CPU. A changed mask warrants a fresh read of this exact set.
pub fn saved_groups(mut groups: Groups, cpus: &Set) -> Option<Groups> {
    if groups.is_empty() {
        return None;
    }
    let mut missing = cpus.clone();
    for row in &mut groups {
        row.retain(|cpu| {
            missing.remove(cpu);
            cpus.contains(cpu)
        });
    }
    if !missing.is_empty() {
        return None;
    }
    groups.retain(|row| !row.is_empty());
    Some(groups)
}

pub fn cap(physical: usize, limit: usize, used: impl FnOnce() -> usize) -> Option<usize> {
    (physical <= limit).then(|| used().max(1))
}
pub fn intersects(groups: &Groups, cpus: &Set) -> usize {
    groups
        .iter()
        .filter(|row| row.iter().any(|c| cpus.contains(c)))
        .count()
}
fn subset(row: &[Cpu], set: &Set) -> bool {
    row.iter().all(|c| set.contains(c))
}
pub fn kept(groups: &Groups, fast: &Set, keep: i64) -> Option<Set> {
    let n = groups.len();
    if keep >= n as i64 {
        return None;
    }
    let count = if keep < 0 {
        n.saturating_sub(keep.unsigned_abs() as usize)
    } else {
        keep as usize
    };
    let quick = groups.iter().filter(|row| subset(row, fast));
    let slow = groups.iter().filter(|row| !subset(row, fast));
    Some(quick.chain(slow).take(count).flatten().copied().collect())
}
pub fn boost(
    mut server: Set,
    game: &Set,
    groups: &Groups,
    fast: &Set,
    share: f64,
    minimum_fast: usize,
) -> Result<Option<Set>, Invalid> {
    let mut quick = Vec::new();
    let mut slow = Vec::new();
    for row in groups {
        if subset(row, game) {
            if !fast.is_empty() && subset(row, fast) {
                quick.push(row);
            } else {
                slow.push(row);
            }
        }
    }
    let n = quick.len() + slow.len();
    let k = bounded(n as f64 * share)?.min(n - quick.len().min(minimum_fast));
    if k == 0 {
        return Ok(None);
    }
    for row in slow.iter().rev().chain(quick.iter().rev()).take(k) {
        server.extend(row.iter().copied());
    }
    Ok(Some(server))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn homogeneous() {
        assert_eq!(target(10, 0.25, 0).unwrap(), 2);
        assert_eq!(target(14, 0.25, 0).unwrap(), 4);
        assert_eq!(target(8, 0.25, 99).unwrap(), 4);
        assert_eq!(
            by_position(&[2, 2, 2, 1, 1], 1).unwrap(),
            [false, false, false, true, true]
        );
    }
    #[test]
    fn hybrid() {
        let mut w = vec![2; 6];
        w.extend([1; 8]);
        let mut c = vec![1.; 6];
        c.extend([0.625; 8]);
        let p = plan(
            &w,
            &c,
            Request {
                share: 0.25,
                want: 0,
                requested: "",
                mode: "auto",
                minimum_fast: 4,
                epsilon: 1e-9,
            },
        )
        .unwrap();
        assert_eq!(p.how, "auto: 8 slow + 1 fast cores");
        assert_eq!(
            p.selected.unwrap(),
            (0..14).map(|i| i >= 5).collect::<Vec<_>>()
        );
        let mut sum = Worth::default();
        for _ in 0..5 {
            sum.add(0.4);
        }
        assert_eq!(sum.total(), 2.);
    }
    #[test]
    fn snapshot_must_cover_all_requested_cpus() {
        let groups = vec![vec![1, 2], vec![4, 5], vec![7]];
        assert_eq!(
            saved_groups(groups.clone(), &Set::from([1, 4, 5])),
            Some(vec![vec![1], vec![4, 5]])
        );
        assert!(saved_groups(groups, &Set::from([2, 8])).is_none());
    }
    #[test]
    fn preserve_fast_floor() {
        let groups = vec![vec![0, 1], vec![2, 3], vec![4], vec![5]];
        let fast = Set::from([0, 1, 2, 3]);
        let game = Set::from([0, 1, 2, 3, 4]);
        assert_eq!(
            boost(Set::from([5]), &game, &groups, &fast, 1., 4).unwrap(),
            Some(Set::from([4, 5]))
        );
        assert_eq!(kept(&groups, &fast, 2), Some(fast));
        assert_eq!(cap(4, 4, || intersects(&groups, &game)), Some(3));
        assert_eq!(cap(5, 4, || panic!()), None);
    }
}
