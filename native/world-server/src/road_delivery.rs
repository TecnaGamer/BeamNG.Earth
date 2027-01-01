//! Per-player road update policy. The event loop owns connections and sends.
use std::cmp::Ordering;

pub type Tile = (i64, i64);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Frame {
    First,
    Reloaded,
    Same,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Pose {
    pub teleport: bool,
    pub frame: Frame,
}

/// An explicit cover can be the first pose. A new coordinate frame alone
/// invalidates the last transmission but does not grant teleport priority.
pub fn pose(same_frame: Option<bool>, covered: bool, distance: f64, limit: f64) -> Pose {
    Pose {
        teleport: covered || (same_frame.is_some() && distance > limit),
        frame: match same_frame {
            None => Frame::First,
            Some(false) => Frame::Reloaded,
            Some(true) => Frame::Same,
        },
    }
}

pub fn tick_due(busy: bool, now: f64, last: f64, interval: f64) -> bool {
    !busy && (now - last).partial_cmp(&interval) != Some(Ordering::Less)
}

/// The wire order is numeric (x, y), not lexicographic on the encoded key.
/// All repeated visits to a tile read the same wetness in a single snapshot.
pub fn ordered(mut rows: Vec<(Tile, i64)>) -> Vec<(Tile, i64)> {
    rows.sort_unstable_by_key(|&(tile, _)| tile);
    rows.dedup_by_key(|row| row.0);
    rows
}

pub fn key(zoom: i64, (x, y): Tile) -> String {
    format!("g{zoom}_{x}_{y}")
}

/// Compare with the last successful packet before building a new map.
/// A first empty packet still needs delivery. Call only for an existing map.
pub fn unchanged<E>(
    rows: &[(Tile, i64)],
    zoom: i64,
    previous_len: usize,
    mut lookup: impl FnMut(String) -> Result<Option<i64>, E>,
) -> Result<bool, E> {
    if rows.len() != previous_len {
        return Ok(false);
    }
    for &(tile, wet) in rows {
        if lookup(key(zoom, tile))? != Some(wet) {
            return Ok(false);
        }
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cover_and_reload_are_independent() {
        assert_eq!(
            pose(None, true, 0., 10.),
            Pose {
                teleport: true,
                frame: Frame::First
            }
        );
        assert_eq!(
            pose(Some(false), false, 10., 10.),
            Pose {
                teleport: false,
                frame: Frame::Reloaded
            }
        );
        assert!(pose(Some(true), false, 10.01, 10.).teleport);
        assert!(!pose(None, false, 20., 10.).teleport);
    }

    #[test]
    fn different_footprint_with_the_same_wetness_is_a_change() {
        let rows = [((10, 3), 1)];
        let prior = |k: String| Ok::<_, ()>((k == "g17_10_3").then_some(1));
        assert_eq!(unchanged(&rows, 17, 1, prior), Ok(true));
        assert_eq!(unchanged(&rows, 18, 1, prior), Ok(false));
        assert_eq!(unchanged(&rows, 17, 2, prior), Ok(false));
    }

    #[test]
    fn never_overlap_workers() {
        assert!(tick_due(false, 0., f64::NEG_INFINITY, 1.));
        assert!(tick_due(false, 4., 3., 1.));
        assert!(!tick_due(false, 3.99, 3., 1.));
        assert!(!tick_due(false, 0., 3., 1.));
        assert!(!tick_due(true, 10., 3., 1.));
    }

    #[test]
    fn packet_order_and_duplicate_visits() {
        let rows = vec![((10, 3), 1), ((2, 8), 16), ((2, -1), 0), ((2, 8), 16)];
        assert_eq!(
            ordered(rows)
                .into_iter()
                .map(|(tile, wet)| (key(17, tile), wet))
                .collect::<Vec<_>>(),
            [
                ("g17_2_-1".to_owned(), 0),
                ("g17_2_8".to_owned(), 16),
                ("g17_10_3".to_owned(), 1)
            ]
        );
        assert_eq!(ordered(Vec::new()).len(), 0);
    }
}
