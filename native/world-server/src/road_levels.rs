//! Request order and cache policy shared by live and packed road weather.
use std::cmp::Ordering;

pub type Cell = (f64, f64);
pub type Site = (Cell, i32, i32, i32);

fn compare(a: &Site, b: &Site) -> Ordering {
    // Finite weather coordinates, including signed zero. Pack indices fit exactly.
    a.0.partial_cmp(&b.0)
        .expect("validated cell")
        .then_with(|| (a.1, a.2, a.3).cmp(&(b.1, b.2, b.3)))
}

/// Keep the caller's original indices so integer pack cells stay integers.
pub fn groups(sites: &[Site]) -> Option<Vec<Vec<usize>>> {
    if sites
        .iter()
        .any(|&((x, y), ..)| !x.is_finite() || !y.is_finite())
    {
        return None;
    }
    let mut order: Vec<_> = (0..sites.len()).collect();
    order.sort_by(|&a, &b| compare(&sites[a], &sites[b]));
    order.dedup_by_key(|i| sites[*i]);
    Some(
        order
            .chunk_by(|&a, &b| sites[a].0 == sites[b].0)
            .map(|g| g.to_vec())
            .collect(),
    )
}

/// Hits must precede newly evaluated rows within each cell. Keep the
/// original site positions so providers see misses in sorted order.
pub fn batch(cached: &[bool]) -> (Vec<usize>, Vec<usize>) {
    (0..cached.len()).partition(|&i| cached[i])
}

/// A missing shard is dry permanently only if the pack did not advertise it.
/// An available shard may itself report no levels. Both paths show zero now.
pub fn finish(confirmed: &[bool], has_levels: bool, missing_reference: bool) -> (usize, Vec<bool>) {
    let evals = if has_levels { confirmed.len() } else { 0 };
    (
        evals,
        confirmed
            .iter()
            .map(|&ok| ok && !missing_reference)
            .collect(),
    )
}

/// Failure deadlines belong to the current hour and the active halo only.
pub fn retries(cells: &[Cell], hour: i64, failed: &[(Cell, i64)]) -> Vec<usize> {
    failed
        .iter()
        .enumerate()
        .filter_map(|(i, &(cell, h))| (hour == h && cells.contains(&cell)).then_some(i))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn group_by_cell_then_band_aspect_and_cover() {
        let a = ((1., 0.), 3, -1, 1000);
        let b = ((-1., 3.), 7, 1, 0);
        let c = ((1., -0.), 3, -1, 0);
        assert_eq!(groups(&[a, b, a, c]), Some(vec![vec![1], vec![3, 0]]));
        assert_eq!(groups(&[]), Some(vec![]));
        assert!(groups(&[((f64::NAN, 0.), 1, 0, 0)]).is_none());
    }
    #[test]
    fn mixed_hits_and_due() {
        assert_eq!(batch(&[false, true, false, true]), (vec![1, 3], vec![0, 2]));
        assert_eq!(batch(&[]), (vec![], vec![]));
    }
    #[test]
    fn incomplete_or_unavailable_sites_are_retried() {
        let known = [true, false];
        assert_eq!(finish(&known, true, false), (2, vec![true, false]));
        assert_eq!(finish(&known, false, false), (0, vec![true, false]));
        assert_eq!(finish(&known, false, true), (0, vec![false, false]));
        let a = (1., 2.);
        let b = (0., 9.);
        assert_eq!(retries(&[a], 12, &[(a, 11), (a, 12), (b, 12)]), [1]);
    }
}
