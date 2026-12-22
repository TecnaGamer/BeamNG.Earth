//! File extents in catalogue order. A cell can touch several files on a shared
//! boundary, and later cache keys depend on retaining all of them in order.
pub type Bounds = [f64; 4];

#[inline]
pub fn intersects(b: Bounds, q: Bounds) -> bool {
    b[0] <= q[2] && b[2] >= q[0] && b[1] <= q[3] && b[3] >= q[1]
}

pub fn hits(boxes: &[Bounds], query: Bounds) -> impl Iterator<Item = usize> + '_ {
    boxes
        .iter()
        .enumerate()
        .filter_map(move |(i, b)| intersects(*b, query).then_some(i))
}

pub fn item_name(href: &str) -> &str {
    filename(href.trim_end_matches('/'))
}

pub fn filename(url: &str) -> &str {
    url.rsplit('/').next().unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_edges_points_and_repeated_files_stay_in_order() {
        let boxes = [
            [0., 0., 1., 1.],
            [1., 1., 2., 2.],
            [1., 1., 1., 1.],
            [0., 0., 1., 1.],
            [1.0000000000000002, 1., 2., 2.],
        ];
        assert_eq!(hits(&boxes, [1.; 4]).collect::<Vec<_>>(), [0, 1, 2, 3]);
        assert_eq!(
            hits(&boxes, [1.0000000000000002, 1., 1.1, 1.]).collect::<Vec<_>>(),
            [1, 4]
        );
        assert!(hits(&boxes, [f64::NAN; 4]).next().is_none());
        assert!(hits(&[], [0.; 4]).next().is_none());
    }

    #[test]
    fn item_and_data_filenames_are_different() {
        assert_eq!(item_name("fixture/001/001.json///"), "001.json");
        assert_eq!(filename("fixture/001/part.parquet"), "part.parquet");
        assert_eq!(filename("fixture/"), "");
    }
}
