//! Shared allocations count once per layout. Keep the traversal iterative so a
//! deep or cyclic graph does not consume the call stack.
use std::collections::HashSet;

/// Visit each allocation in depth-first order. `visit` charges the allocation
/// and appends its owned/referenced children in their natural order.
pub fn retained<T, E>(
    root: T,
    identity: impl Fn(&T) -> usize,
    mut visit: impl FnMut(&T, &mut Vec<T>) -> Result<usize, E>,
) -> Result<u128, E> {
    let mut seen = HashSet::new();
    let mut pending = vec![root];
    let mut bytes = 0u128;
    while let Some(node) = pending.pop() {
        if seen.insert(identity(&node)) {
            let start = pending.len();
            bytes += visit(&node, &mut pending)? as u128;
            pending[start..].reverse();
        }
    }
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_backing_store_and_cycle() {
        let mut order = vec![];
        let total = retained(
            0usize,
            |i| *i,
            |&i, pending| {
                order.push(i);
                pending.extend([&[1, 2][..], &[3], &[3], &[0]][i]);
                Ok::<_, ()>([24, 12, 12, 1000][i])
            },
        );
        assert_eq!(total, Ok(1048));
        assert_eq!(order, [0, 1, 3, 2]);
    }

    #[test]
    fn failure_stops_at_first_bad_node() {
        let result = retained(
            0usize,
            |i| *i,
            |&i, pending| {
                if i != 0 {
                    return Err(i);
                }
                pending.extend([1, 2]);
                Ok(4)
            },
        );
        assert_eq!(result, Err(1));
    }
}
