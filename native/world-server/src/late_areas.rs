//! Which completed road plans can replace provisional ground as one area.
//! Coordinates are south/west/north/east in degrees or x0/y0/x1/y1 in metres.
use std::collections::BTreeMap;

pub type Bounds = [f64; 4];
pub type Cell = (i64, i64, i64);

fn padded(a: Bounds, b: Bounds, gap: f64) -> bool {
    a[0] <= b[2] + gap && b[0] <= a[2] + gap && a[1] <= b[3] + gap && b[1] <= a[3] + gap
}

fn overlaps(a: Bounds, b: Bounds) -> bool {
    a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]
}

/// Keep the comparisons directional: subtracting the gap instead changes
/// the last bit at some boundaries. No pairwise array is needed.
pub fn touch(a: &[Bounds], b: &[Bounds], gap: f64) -> bool {
    // For long lists reject a row outside the other cell's bounds
    // before checking each pair. A NaN disables this shortcut only.
    let broad = if a.len() >= 8 && b.len() >= 8 {
        extent(b)
    } else {
        None
    };
    a.iter().any(|&x| {
        broad.is_none_or(|bounds| padded(x, bounds, gap)) && b.iter().any(|&y| padded(x, y, gap))
    })
}

pub fn neighbors((z, x, y): Cell, (level, i, j): Cell) -> bool {
    level == z && x.abs_diff(i) <= 2 && y.abs_diff(j) <= 2
}

pub fn on_block(boxes: &[Bounds], block: Bounds) -> bool {
    boxes.iter().any(|&b| overlaps(b, block))
}

fn extent(boxes: &[Bounds]) -> Option<Bounds> {
    let mut extent = [
        f64::INFINITY,
        f64::INFINITY,
        f64::NEG_INFINITY,
        f64::NEG_INFINITY,
    ];
    for &[s, w, n, e] in boxes {
        // The original broad-phase minima and maxima propagate NaNs.
        if s.is_nan() || w.is_nan() || n.is_nan() || e.is_nan() {
            return None;
        }
        extent = [
            extent[0].min(s),
            extent[1].min(w),
            extent[2].max(n),
            extent[3].max(e),
        ];
    }
    Some(extent)
}

/// Indices in lookup order. A tile on the edge alone is not affected.
pub fn tiles_on(boxes: &[Bounds], tiles: &[Bounds]) -> Vec<usize> {
    let Some(extent) = extent(boxes) else {
        return Vec::new();
    };
    tiles
        .iter()
        .enumerate()
        .filter_map(|(i, &t)| (overlaps(extent, t) && on_block(boxes, t)).then_some(i))
        .collect()
}

fn root(group: &mut [usize], mut i: usize) -> usize {
    while group[i] != i {
        group[i] = group[group[i]];
        i = group[i];
    }
    i
}

/// A log can contain several versions of one cell. Only join to a link
/// still present in this snapshot, even if two entries name a missing cell.
pub fn areas(log: &[(Cell, Vec<Cell>)]) -> Vec<Vec<usize>> {
    let mut group: Vec<_> = (0..log.len()).collect();
    let mut at = BTreeMap::new();
    for (i, (cell, _)) in log.iter().enumerate() {
        group[i] = *at.entry(*cell).or_insert(i);
    }
    for (i, (_, links)) in log.iter().enumerate() {
        for other in links {
            if let Some(&j) = at.get(other) {
                let a = root(&mut group, i);
                group[a] = root(&mut group, j);
            }
        }
    }
    // Return the original order within each area and order the areas
    // by first occurrence, independent of link iteration and union order.
    let mut index = vec![None; log.len()];
    let mut out = Vec::new();
    for i in 0..log.len() {
        let slot = index[root(&mut group, i)].get_or_insert_with(|| {
            out.push(Vec::new());
            out.len() - 1
        });
        out[*slot].push(i);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inclusive_contact_and_exclusive_occupation() {
        let a = [[0., 0., 1., 1.]];
        let edge = [1., 0., 2., 1.];
        let gap = [1. + 1e-4, 0., 2., 1.];
        assert!(touch(&a, &[edge], 0.));
        assert!(touch(&a, &[gap], 1e-4));
        assert!(!on_block(&a, edge));
        assert_eq!(tiles_on(&a, &[edge, a[0], gap, a[0]]), [1, 3]);
        assert!(tiles_on(&[[f64::NAN, 0., 1., 1.], a[0]], &a).is_empty());
        assert!(!touch(&a, &[], 1e-4));
    }

    #[test]
    fn one_bad_row_must_not_hide_a_contact() {
        let mut boxes = [[0., 0., 1., 1.]; 10];
        let other = [[2., 2., 3., 3.]; 12];
        assert!(!touch(&other, &boxes, 1e-4));
        boxes[0][0] = f64::NAN;
        boxes[9] = other[0];
        assert!(touch(&other, &boxes, 1e-4));
    }

    #[test]
    fn levels_and_neighborhood() {
        let a = (14, 20, 30);
        assert!(neighbors(a, (14, 18, 32)));
        assert!(!neighbors(a, (14, 23, 30)));
        assert!(!neighbors(a, (15, 20, 30)));
    }

    #[test]
    fn removed_links_duplicates_and_order() {
        let (a, b, c, d) = ((14, 1, 1), (14, 2, 1), (14, 3, 1), (14, 4, 1));
        let log = [(b, vec![d]), (a, vec![d]), (c, vec![b]), (b, vec![])];
        assert_eq!(areas(&log), [vec![0, 2, 3], vec![1]]);
        assert_eq!(
            areas(&[(b, vec![c]), (a, vec![b]), (c, vec![a])]),
            [vec![0, 1, 2]]
        );
        assert!(areas(&[]).is_empty());
    }
}
