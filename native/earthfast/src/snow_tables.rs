//! Terrain snow rows and the road shares used for texture keys.
//! The single-table, live local and packed paths share these decisions.
use crate::snow;
pub(super) mod py;

pub(super) const LEVELS: [i64; 4] = [0, 2, 5, 8];
pub(super) const STEP: i64 = 3;
// Nearest level in eighths, with the lower level winning a tie.
const SNAP: [i64; 9] = [0, 0, 2, 2, 5, 5, 5, 8, 8];

type Band = [i64; 5];
type Row = [i64; 4];

fn rows(bands: &[Band; 8], previous: &[i64], relief: Option<i64>) -> (Vec<Row>, [i64; 8]) {
    let z = (bands[2][0] - i64::from(snow::BAND_DZ[2])) as i32;
    let depths = bands.map(|[_, pole, equator, forest, age]| [pole, equator, forest, age]);
    match relief {
        Some(top) => snow::band_table_relief(&depths, z, previous, top),
        None => {
            let full = snow::band_table(&depths, z, previous);
            (full.to_vec(), full.map(|r| r[2]))
        }
    }
}

// Class-major W3 input, zone-major texture counts. Without a W3 look the
// caller of w2_table still gets the original five lane shares.
fn shares(conditions: &[u8], look: Option<[[i64; 3]; 5]>) -> Vec<i64> {
    match look {
        Some(zones) => (0..3)
            .flat_map(|z| zones.iter().map(move |c| c[z]))
            .collect(),
        None => conditions.iter().copied().map(snow::road_share).collect(),
    }
}

fn slots(mut road: Vec<i64>) -> Result<Vec<i64>, usize> {
    for s in &mut road {
        *s = (*s).clamp(0, 8);
    }
    match road.len() {
        5 => {
            road.reserve(10);
            road.extend_from_within(0..5);
            road.extend_from_within(0..5);
        }
        15 => {}
        n => return Err(n),
    }
    Ok(road)
}

#[derive(Debug, PartialEq)]
enum Update {
    Repeat,
    Clear,
    Wait(Vec<Option<i64>>),
    Draw(Vec<i64>),
}

#[derive(Debug, PartialEq)]
enum BadIndex {
    Share,
    Pending,
}

// A cell may be seen by several anchors in one hour. Count that hour once.
// A first table or changed terrain rows already invalidate the photos.
fn update(
    road: Option<&[i64]>,
    pending: Option<(&[Option<i64>], f64)>,
    raw: &[i64],
    hour: f64,
) -> Result<Update, BadIndex> {
    if road.is_some() && pending.is_some_and(|(_, t)| t == hour) {
        return Ok(Update::Repeat);
    }
    let mut new = Vec::with_capacity(raw.len());
    let mut changed = false;
    let mut confirmed = false;
    for (k, &v) in raw.iter().enumerate() {
        // ROAD_SNAP was a tuple. Keep negative indices within its length.
        let i = if v < 0 { v + SNAP.len() as i64 } else { v };
        let level = *SNAP.get(i as usize).ok_or(BadIndex::Share)?;
        new.push(level);
        if let Some(old) = road.and_then(|s| s.get(k)) {
            if old.abs_diff(v) >= STEP as u64 {
                changed = true;
                if let Some((levels, t)) = pending {
                    if !confirmed && hour - t == 3600. {
                        confirmed = *levels.get(k).ok_or(BadIndex::Pending)? == Some(level);
                    }
                }
            }
        }
    }
    let Some(old) = road else {
        return Ok(Update::Draw(new));
    };
    if !changed {
        return Ok(Update::Clear);
    }
    if confirmed {
        return Ok(Update::Draw(new));
    }
    let levels = new
        .into_iter()
        .enumerate()
        .map(|(k, v)| {
            old.get(k)
                .filter(|a| a.abs_diff(raw[k]) >= STEP as u64)
                .map(|_| v)
        })
        .collect();
    Ok(Update::Wait(levels))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn nearest_with_lower_ties() {
        for (v, &level) in SNAP.iter().enumerate() {
            assert_eq!(
                Some(&level),
                LEVELS.iter().min_by_key(|l| l.abs_diff(v as i64))
            );
        }
    }
    #[test]
    fn a_confirmed_slot_repaints_the_whole_cell() {
        let old = Some(&[0, 5][..]);
        let p = Some((&[Some(5), None][..], 3600.));
        assert_eq!(update(old, p, &[8, 2], 3600.), Ok(Update::Repeat));
        assert_eq!(update(old, p, &[4, 2], 7200.), Ok(Update::Draw(vec![5, 2])));
        assert_eq!(
            update(old, p, &[4, 2], 10800.),
            Ok(Update::Wait(vec![Some(5), Some(2)]))
        );
        assert_eq!(update(old, p, &[2, 5], 7200.), Ok(Update::Clear));
        assert_eq!(
            update(None, p, &[1, 7], 3600.),
            Ok(Update::Draw(vec![0, 8]))
        );
    }
    #[test]
    fn zones_preserve_class_order() {
        let road = shares(
            &[],
            Some([[0, 1, 2], [1, 2, 3], [2, 3, 4], [3, 4, 5], [4, 5, 6]]),
        );
        assert_eq!(road, [0, 1, 2, 3, 4, 1, 2, 3, 4, 5, 2, 3, 4, 5, 6]);
        assert_eq!(slots(vec![-1, 1, 2, 3, 9]), Ok([0, 1, 2, 3, 8].repeat(3)));
        assert_eq!(slots(vec![]), Err(0));
    }
}
