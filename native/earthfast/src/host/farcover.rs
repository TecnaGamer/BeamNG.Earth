//! Previous-anchor tiles can leave only when no pending tile overlaps them.
//! Only the pending snapshot may be permuted. Removal order is wire order.
type Rect = [f64; 4];

pub fn overlaps(a: &Rect, b: &Rect) -> bool {
    a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]
}

const LEAF: usize = 12;

struct Node {
    bounds: Rect,
    right: usize,
}

fn union(a: Rect, b: Rect) -> Rect {
    [
        a[0].min(b[0]),
        a[1].min(b[1]),
        a[2].max(b[2]),
        a[3].max(b[3]),
    ]
}

// Split on alternating axes. Every branch owns the same two halves during
// construction and lookup. Its left child immediately follows it in nodes.
fn build(boxes: &mut [Rect], axis: usize, nodes: &mut Vec<Node>) -> Rect {
    let i = nodes.len();
    nodes.push(Node {
        bounds: boxes[0],
        right: 0,
    });
    let bounds = if boxes.len() <= LEAF {
        boxes[1..].iter().copied().fold(boxes[0], union)
    } else {
        let mid = boxes.len() / 2;
        boxes.select_nth_unstable_by(mid, |a, b| a[axis].total_cmp(&b[axis]));
        let (left, right) = boxes.split_at_mut(mid);
        let a = build(left, 1 - axis, nodes);
        nodes[i].right = nodes.len();
        union(a, build(right, 1 - axis, nodes))
    };
    nodes[i].bounds = bounds;
    bounds
}

fn intersects(tile: &Rect, boxes: &[Rect], nodes: &[Node], i: usize) -> bool {
    let node = &nodes[i];
    if !overlaps(tile, &node.bounds) {
        return false;
    }
    if node.right == 0 {
        return boxes.iter().any(|b| overlaps(tile, b));
    }
    let (left, right) = boxes.split_at(boxes.len() / 2);
    intersects(tile, left, nodes, i + 1) || intersects(tile, right, nodes, node.right)
}

/// Compact the old snapshot in place. The caller still owns the keys and
/// decides when to retire and announce each tile.
pub fn removable<K>(old: &mut Vec<(K, Rect)>, pending: &mut [Rect]) {
    if pending.is_empty() || old.is_empty() {
        return;
    }
    // A rebase can start with far more pending tiles than old ones.
    // Bound the index by the old view and stop as soon as it is covered.
    const DIRECT: usize = 384;
    if old.len() < DIRECT || pending.len() < 64 {
        old.retain(|(_, tile)| !pending.iter().any(|b| overlaps(tile, b)));
        return;
    }
    let mut nodes = Vec::new();
    for batch in pending.chunks_mut(old.len()) {
        // Early coarse tiles can cover the view without an index.
        let (early, rest) = batch.split_at_mut(batch.len().min(4));
        old.retain(|(_, tile)| !early.iter().any(|b| overlaps(tile, b)));
        if old.is_empty() {
            break;
        }
        if old.len() < DIRECT || rest.len() < 60 {
            old.retain(|(_, tile)| !rest.iter().any(|b| overlaps(tile, b)));
            continue;
        }
        nodes.clear();
        nodes.reserve(2 * rest.len().div_ceil(LEAF).next_power_of_two());
        build(rest, 0, &mut nodes);
        old.retain(|(_, tile)| !intersects(tile, rest, &nodes, 0));
        if old.is_empty() {
            break;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn edge_touch_and_wire_order() {
        let b = [0., 0., 1., 1.];
        let mut old = vec![
            (7, [1., 0., 2., 1.]),
            (3, [1.0f64.next_down(), 0., 2., 1.]),
            (1, [0., -1., 1., 0.]),
            (8, b),
        ];
        removable(&mut old, &mut [b]);
        assert_eq!(old.iter().map(|v| v.0).collect::<Vec<_>>(), [7, 1]);
        let copy = old.clone();
        removable(&mut old, &mut []);
        assert_eq!(old, copy);
    }

    fn compare(mut pending: Vec<Rect>) {
        let mut old: Vec<_> = (0..512)
            .map(|i| {
                let x = (i % 32) as f64;
                let y = (i / 32) as f64;
                (i, [x, y, x + 1., y + 1.])
            })
            .collect();
        let expected: Vec<_> = old
            .iter()
            .copied()
            .filter(|(_, a)| {
                !pending
                    .iter()
                    .any(|b| a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3])
            })
            .collect();
        removable(&mut old, &mut pending);
        assert_eq!(old, expected);
    }

    #[test]
    fn many_overlaps_and_gaps() {
        for size in [1, 63, 64, 65, 99, 100, 101, 257, 1373] {
            compare(
                (0..size)
                    .map(|i| {
                        let x = (i * 71 % 67) as f64 - 20.;
                        let y = (i * 37 % 41) as f64 - 4.;
                        [x, y, x + 1. + (i % 3) as f64, y + 1.]
                    })
                    .collect(),
            );
        }
    }

    #[test]
    fn exceptional_bounds_preserve_direct_comparisons() {
        let mut p = vec![[f64::NAN; 4]; 245];
        p.extend([
            [0., 0., 0., 0.],
            [5.8, 9., 5.2, 10.],
            [20., 2., f64::INFINITY, 5.],
            [f64::NEG_INFINITY, 0., 3., 7.],
            [-0., 3., 1., 3.5],
            [1., f64::NAN, 4., 11.],
        ]);
        compare(p);
    }

    #[test]
    fn only_the_last_batch_overlaps() {
        let mut p = vec![[99., 0., 100., 1.]; 1024];
        p.extend([[10., 0., 32., 16.], [3., 0., 4., 12.]]);
        compare(p);
    }

    #[test]
    fn coarse_prefix_leaves_few_to_check() {
        let mut p = vec![[0., 0., 32., 15.]; 128];
        p.push([9., 15., 11., 16.]);
        compare(p);
    }
}
