//! Anchor retirement thresholds. All IDs below a cutoff can be retired,
//! except for anchors still used by a worker or a game connection.
use std::collections::BTreeSet;

/// Include pending prepare pins in `known`, even before publication.
pub fn has_older(cutoff: u64, known: &BTreeSet<u64>) -> bool {
    known.first().is_some_and(|&id| id < cutoff)
}

/// Consume all runnable cutoffs before starting work. The largest one
/// covers the others. A held anchor exactly at the cutoff stays live.
pub fn take_ready(ready: &mut BTreeSet<u64>, held: &BTreeSet<u64>) -> Option<u64> {
    let last = *ready.last()?;
    let floor = held.first().copied().unwrap_or(u64::MAX);
    if last <= floor {
        ready.clear();
        return Some(last);
    }
    let cutoff = *ready.range(..=floor).next_back()?;
    // The largest pending cutoff is strictly above floor here.
    *ready = ready.split_off(&(floor + 1));
    Some(cutoff)
}

/// Run after retirement, including any cutoff requeued by a busy worker.
/// Two consecutive eligible cutoffs are equivalent until some known or
/// held ID falls between them. Keep only the last cutoff in each group.
/// Query the sorted sets directly to avoid scanning all anchors per cutoff.
pub fn compact(ready: &mut BTreeSet<u64>, held: &BTreeSet<u64>, known: &BTreeSet<u64>) {
    let Some(&first) = known.first() else {
        ready.clear();
        return;
    };
    if ready.len() <= 1 {
        ready.retain(|&cutoff| first < cutoff);
        return;
    }
    let mut cutoffs = std::mem::take(ready).into_iter().peekable();
    while let Some(k) = cutoffs.next() {
        if k <= first {
            continue;
        }
        if cutoffs.peek().is_none_or(|&next| {
            known.range(k..next).next().is_some() || held.range(k..next).next().is_some()
        }) {
            ready.insert(k);
        }
    }
}

/// Preserve publication order for the caller's file and cache cleanup.
/// A prepare pin can precede publication. It always requests a retry
/// below the cutoff, whereas other busy IDs matter only while published.
pub fn retire(
    cutoff: u64,
    published: impl IntoIterator<Item = u64>,
    pins: &BTreeSet<u64>,
    busy: &BTreeSet<u64>,
) -> (Vec<u64>, bool) {
    let mut retry = pins.first().is_some_and(|&id| id < cutoff);
    let mut forget = Vec::new();
    for id in published {
        if id < cutoff {
            if pins.contains(&id) || busy.contains(&id) {
                retry = true;
            } else {
                forget.push(id);
            }
        }
    }
    (forget, retry)
}

#[cfg(test)]
mod tests {
    use super::*;
    type Ids = BTreeSet<u64>;

    fn sets() -> Vec<Ids> {
        (0..32)
            .map(|mask| {
                [0, 1, 5, u64::MAX - 1, u64::MAX]
                    .into_iter()
                    .enumerate()
                    .filter_map(|(i, id)| (mask & (1 << i) != 0).then_some(id))
                    .collect()
            })
            .collect()
    }

    #[test]
    fn matches_two_stage_server_pass_including_retries() {
        let cases = sets();
        for pending in &cases {
            for held in &cases {
                let mut ready = pending.clone();
                let picked = take_ready(&mut ready, held);
                let mut remaining = pending.clone();
                let mut runnable = None;
                for &k in pending {
                    if held.iter().all(|&id| k <= id) {
                        remaining.remove(&k);
                        runnable = Some(k);
                    }
                }
                assert_eq!(picked, runnable);
                assert_eq!(ready, remaining);

                for retry in [false, true] {
                    if retry {
                        remaining.extend(runnable);
                        ready.extend(picked);
                    }
                    for known in &cases {
                        // Previous server rule: scan all known and held
                        // points, replacing the last cutoff in a gap.
                        let mut keep = Vec::new();
                        for &k in &remaining {
                            if !known.iter().any(|&a| a < k) {
                                continue;
                            }
                            if let Some(&prev) = keep.last() {
                                if !known.iter().chain(held).any(|&a| prev <= a && a < k) {
                                    keep.pop();
                                }
                            }
                            keep.push(k);
                        }
                        let mut got = ready.clone();
                        compact(&mut got, held, known);
                        assert!(got.iter().copied().eq(keep));
                    }
                }
            }
        }
    }

    #[test]
    fn schedule_and_retire_match_snapshot_with_unpublished_pins() {
        let cases = sets();
        for published in &cases {
            let order: Vec<_> = published.iter().rev().copied().collect();
            for pins in &cases {
                let known = published | pins;
                for busy in &cases {
                    for cutoff in [0, 1, 2, 5, u64::MAX] {
                        let older = known.iter().any(|&id| id < cutoff);
                        assert_eq!(has_older(cutoff, &known), older);
                        let mut retry = known.difference(published).any(|&id| id < cutoff);
                        let mut expected = Vec::new();
                        for &id in &order {
                            if id >= cutoff {
                                continue;
                            }
                            if busy.contains(&id) || pins.contains(&id) {
                                retry = true;
                            } else {
                                expected.push(id);
                            }
                        }
                        assert_eq!(
                            retire(cutoff, order.iter().copied(), pins, busy),
                            (expected, retry)
                        );
                    }
                }
            }
        }
    }
}
