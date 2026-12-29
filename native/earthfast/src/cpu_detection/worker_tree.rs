//! Worker placement when enabling or restoring the temporary loading boost.
use std::collections::{HashMap, HashSet};
pub(super) type Pid = i64;
pub(super) type Children = HashMap<Pid, Vec<Pid>>;

// The parenthesized process name in /proc/<pid>/stat can itself contain ')'.
pub(super) fn parent(stat: &str) -> Option<Pid> {
    stat.rsplit_once(')')?
        .1
        .split_whitespace()
        .nth(1)?
        .parse()
        .ok()
}

pub(super) fn place<E>(
    windows: bool,
    root: Option<Pid>,
    own: impl Fn() -> Result<Pid, E>,
    active: impl FnOnce() -> Result<Vec<Pid>, E>,
    snapshot: impl FnOnce() -> Result<Children, E>,
    mut write: impl FnMut(Pid) -> Result<usize, E>,
) -> Result<usize, E> {
    // Never inspect the entire system for the running server. On a busy
    // machine that stalls the event loop for seconds at the start of a boost.
    let local = match root {
        None => true,
        Some(pid) => pid == own()?,
    };
    if local {
        let server = own()?;
        let mut workers = active()?;
        // The Windows list is visited forward. Linux used a LIFO stack.
        // Keep its second PID lookup for the default root and avoid a map
        // and a copy of the worker vector on this frequent path.
        let mut first = server;
        if !windows {
            first = match root {
                Some(pid) if pid != 0 => pid,
                _ => own()?,
            };
            workers.reverse();
        }
        let mut count = write(first)?;
        if first == server {
            for pid in workers {
                count += write(pid)?;
            }
        }
        return Ok(count);
    }
    let mut kids = snapshot()?;
    let first = match root {
        Some(pid) if windows || pid != 0 => pid,
        _ => own()?,
    };
    let mut todo = vec![first];
    let mut seen = HashSet::new();
    let mut count = 0;
    while let Some(pid) = todo.pop() {
        if windows && !seen.insert(pid) {
            continue;
        }
        // Consume each adjacency list once. PID reuse during the walk
        // must not let a stale parent cycle grow the stack indefinitely.
        if let Some(workers) = kids.remove(&pid) {
            todo.extend(workers);
        }
        count += write(pid)?;
    }
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn read_after_final_paren() {
        assert_eq!(parent("23 (a ) (b) R 17 1"), Some(17));
        for stat in ["", "1 foo S 9", "1 () S", "1 (foo) S bad"] {
            assert_eq!(parent(stat), None);
        }
    }
    #[test]
    fn own_tree_avoids_a_walk() {
        for windows in [true, false] {
            let mut order = vec![];
            let n = place::<()>(
                windows,
                None,
                || Ok(1),
                || Ok(vec![3, 2]),
                || panic!(),
                |pid| {
                    order.push(pid);
                    Ok(1)
                },
            );
            assert_eq!(n, Ok(3));
            assert_eq!(order, if windows { [1, 3, 2] } else { [1, 2, 3] });
        }
    }
    #[test]
    fn tolerate_cycle_and_denial() {
        let mut order = vec![];
        let n = place::<()>(
            true,
            Some(7),
            || Ok(1),
            || panic!(),
            || Ok(HashMap::from([(7, vec![3, 8, 3]), (3, vec![7, 4])])),
            |pid| {
                order.push(pid);
                Ok(usize::from(pid != 3))
            },
        );
        assert_eq!(n, Ok(3));
        assert_eq!(order, [7, 3, 4, 8]);
    }
    #[test]
    fn keep_children_after_failed_parent() {
        let mut order = vec![];
        let n = place::<()>(
            false,
            Some(7),
            || Ok(1),
            || panic!(),
            || Ok(HashMap::from([(7, vec![2, 3]), (3, vec![4])])),
            |pid| {
                order.push(pid);
                Ok(if pid == 3 { 0 } else { 2 })
            },
        );
        assert_eq!(n, Ok(6));
        assert_eq!(order, [7, 3, 4, 2]);
    }
}
