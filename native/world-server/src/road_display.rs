//! Shared presentation of hourly road levels, independent of weather I/O.
use std::collections::BTreeMap;

pub const WET_STEPS: i64 = 16;
pub type Tile = (i64, i64);
pub type Patch = (bool, Vec<Tile>);

/// Each group carries its client's teleport flag. A held tile must keep
/// updating, but holding it alone does not qualify it for an instant swap.
pub fn coverage(patches: Vec<Patch>, held: Vec<Patch>) -> (Vec<Tile>, Vec<bool>) {
    let mut flags = BTreeMap::new();
    for (teleport, keys) in patches {
        for key in keys {
            *flags.entry(key).or_insert(true) &= teleport;
        }
    }
    for (teleport, keys) in held {
        for key in keys {
            *flags.entry(key).or_insert(false) &= teleport;
        }
    }
    flags.into_iter().unzip()
}

/// A tile's fixed delay (s, 0..max_s) before it follows a change of its target (an hourly step rolls through the area
/// instead of flipping it): splitmix64 of its index.
pub fn delay_s(gx: i64, gy: i64, max_s: i64) -> i64 {
    if max_s <= 0 {
        return 0;
    }
    let mut x = (gx as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15)
        ^ (gy as u64).wrapping_add(0xD1B5_4A32_D192_ED03);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    x ^= x >> 31;
    (x % (max_s as u64 + 1)) as i64
}

pub(crate) fn index_of(tiles: &[(i64, i64)]) -> Vec<usize> {
    let mut idx: Vec<usize> = (0..tiles.len()).collect();
    idx.sort_by_key(|&i| tiles[i]);
    idx
}

fn find(tiles: &[(i64, i64)], sorted: &[usize], t: (i64, i64)) -> Option<usize> {
    sorted
        .binary_search_by_key(&t, |&i| tiles[i])
        .ok()
        .map(|p| sorted[p])
}

pub(crate) const WORLD: i64 = 1 << 17; // road geotile zoom

pub(crate) fn neighbours(tiles: &[(i64, i64)], sorted: &[usize], i: usize) -> Vec<usize> {
    let (x, y) = tiles[i];
    [
        ((x - 1).rem_euclid(WORLD), y),
        ((x + 1).rem_euclid(WORLD), y),
        (x, y - 1),
        (x, y + 1),
    ]
    .iter()
    .filter_map(|&t| find(tiles, sorted, t))
    .collect()
}

/// The lower Lipschitz envelope of each component over the tiles' 4-neighbour grid: out[i] = min over the tiles j
/// connected to i of (v[j] + their grid distance), so neighbours differ by at most one step and no tile gets more
/// than its own value. The unique fixed point of out = min(v, min of the neighbours + 1): the same whatever the order.
pub fn smooth(tiles: &[(i64, i64)], v: &[Vec<i64>]) -> Vec<Vec<i64>> {
    let sorted = index_of(tiles);
    let nb: Vec<Vec<usize>> = (0..tiles.len())
        .map(|i| neighbours(tiles, &sorted, i))
        .collect();
    let mut out: Vec<Vec<i64>> = v.to_vec();
    loop {
        let mut changed = false;
        // Gauss-Seidel sweeps propagate a minimum along a whole row or column.
        // Values only decrease; the fixed point is unique even for disjoint patches.
        for &i in sorted.iter().chain(sorted.iter().rev()) {
            for &j in &nb[i] {
                for c in 0..out[i].len().min(out[j].len()) {
                    let ceiling = out[j][c] + 1;
                    if out[i][c] > ceiling {
                        out[i][c] = ceiling;
                        changed = true;
                    }
                }
            }
        }
        if !changed {
            return out;
        }
    }
}

pub type HourlyLevels = (Vec<i64>, Vec<i64>, i64);

/// Two independently smoothed hourly vectors and the distance to missing input.
pub fn targets<const NL: usize>(
    halo: &[(i64, i64)],
    states: &[HourlyLevels],
    sites: &[usize],
    centres: &[usize],
    offsets: Option<&[i64]>,
    second: i64,
) -> Vec<Vec<i64>> {
    let raw: Vec<_> = sites
        .iter()
        .enumerate()
        .map(|(i, &k)| {
            let Some((previous, current, wet)) = states.get(k) else {
                return vec![0; 2 * NL + 2];
            };
            let mut row = current.clone();
            row.extend(previous);
            row.push(offsets.map_or(*wet, |x| edge_wet(x[i], second - 64)));
            row.push(WET_STEPS);
            row
        })
        .collect();
    let smoothed = smooth(halo, &raw);
    centres.iter().map(|&i| smoothed[i].clone()).collect()
}

/// One easing tick: each tile whose levels are not its target's (and that is ready: its delay passed) steps every
/// component one level toward the target, unless that step would leave it more than one level from a neighbour's
/// shown level where it was not already; nearest the player first (squared tile distance, then the index), at most
/// max_changes tiles (urgent tiles first and outside the count: a tile under teleport cover). Returns the tiles
/// changed, in order; shown is updated in place.
#[allow(clippy::too_many_arguments)]
pub fn ease(
    tiles: &[(i64, i64)],
    shown: &mut [Vec<i64>],
    target: &[Vec<i64>],
    ready: &[bool],
    urgent: &[bool],
    players: &[(i64, i64)],
    max_changes: usize,
    cursor: usize,
) -> (Vec<usize>, usize) {
    let sorted = index_of(tiles);
    let mut changed = Vec::new();
    let mut players = players.to_vec();
    players.sort_unstable();
    players.dedup();
    let n = players.len().max(1);
    // Within each footprint, nearest first. Interleave the footprints, with a
    // grant-based rotation so a pair of moving players cannot monopolise both slots.
    let mut groups = vec![Vec::new(); n];
    for i in 0..tiles.len() {
        if shown[i] == target[i] || urgent[i] || !ready[i] {
            continue;
        }
        let (distance, owner) = players
            .iter()
            .enumerate()
            .map(|(j, &(x, y))| {
                let dx = (tiles[i].0 - x).rem_euclid(WORLD);
                let (dx, dy) = (dx.min(WORLD - dx), tiles[i].1 - y);
                (dx * dx + dy * dy, j)
            })
            .min()
            .unwrap_or((0, 0));
        groups[owner].push((distance, tiles[i], i));
    }
    for group in &mut groups {
        group.sort_unstable_by(|a, b| b.cmp(a)); // nearest first when popped
    }
    // Compute the urgent region as a batch. Both bounds extend the fixed
    // ordinary boundary inward, so adjacent covered tiles can jump together.
    if urgent.iter().any(|&u| u) {
        let bounds: Vec<_> = shown
            .iter()
            .zip(urgent)
            .map(|(v, &u)| {
                v.iter()
                    .flat_map(|&s| if u { [WET_STEPS, WET_STEPS] } else { [s, -s] })
                    .collect()
            })
            .collect();
        let bounds = smooth(tiles, &bounds);
        for i in 0..tiles.len() {
            if !urgent[i] {
                continue;
            }
            let next: Vec<_> = target[i]
                .iter()
                .enumerate()
                .map(|(c, &v)| v.min(bounds[i][2 * c]).max(-bounds[i][2 * c + 1]))
                .collect();
            if next != shown[i] {
                shown[i] = next;
                changed.push(i);
            }
        }
    }
    let mut next_cursor = cursor;
    let mut owner = cursor % n;
    let mut skipped = 0;
    let mut grants = 0;
    while grants < max_changes && skipped < n {
        skipped += 1;
        while let Some((_, _, i)) = groups[owner].pop() {
            let nb = neighbours(tiles, &sorted, i);
            let mut next = shown[i].clone();
            for c in 0..next.len().min(target[i].len()) {
                let cur = shown[i][c];
                let want = cur + (target[i][c] - cur).signum();
                if want == cur {
                    continue;
                }
                let ok = nb.iter().all(|&j| {
                    let w = shown[j].get(c).copied().unwrap_or(want);
                    (want - w).abs() <= 1 || (want - w).abs() < (cur - w).abs()
                });
                if ok {
                    next[c] = want;
                }
            }
            if next != shown[i] {
                shown[i] = next;
                changed.push(i);
                grants += 1;
                skipped = 0;
                next_cursor = (owner + 1) % n;
                break;
            }
        }
        owner = (owner + 1) % n;
    }
    (changed, next_cursor)
}

/// The `edge` field's wetness of a tile whose centre is x m east of the anchor, the edge at edge_x m: wet west of it.
pub fn edge_wet(x_m: i64, edge_x_m: i64) -> i64 {
    if x_m < edge_x_m {
        WET_STEPS
    } else {
        0
    }
}

/// A weather snapshot computed before the server reads the published levels.
/// Only complete tiles produce a new entry. Incomplete tiles keep the previous object.
pub struct Presentation {
    tiles: Vec<Tile>,
    current: Vec<Vec<i64>>,
    wet: Vec<i64>,
    delivery: Vec<Vec<i64>>,
    valid: Vec<bool>,
    urgent: Vec<bool>,
}

pub type Levels = (Vec<i64>, Vec<i64>, i64);
pub struct Changes {
    pub staged: Vec<Option<Levels>>,
    pub changed: Vec<Tile>,
    pub cursor: usize,
}

impl Presentation {
    /// None means the pack expired. Its whole footprint immediately returns to bare.
    pub fn prepare<const NL: usize>(
        tiles: Vec<Tile>,
        covered: Vec<bool>,
        rows: Option<Vec<Vec<i64>>>,
        second: i64,
        field: bool,
        max_delay: i64,
    ) -> Option<Self> {
        let n = tiles.len();
        if covered.len() != n {
            return None;
        }
        let expired = rows.is_none();
        let rows = rows.unwrap_or_else(|| {
            let mut bare = vec![0; 2 * NL + 2];
            bare[2 * NL + 1] = WET_STEPS;
            vec![bare; n]
        });
        if rows.len() != n || rows.iter().any(|row| row.len() != 2 * NL + 2) {
            return None;
        }
        let mut current = Vec::with_capacity(n);
        let mut wet = Vec::with_capacity(n);
        let mut delivery = Vec::with_capacity(n);
        let mut valid = Vec::with_capacity(n);
        let mut urgent = Vec::with_capacity(n);
        for ((&(x, y), covered), mut row) in tiles.iter().zip(covered).zip(rows) {
            let ok = row[2 * NL + 1] == WET_STEPS;
            let jump = expired || (covered && ok);
            valid.push(ok);
            urgent.push(jump);
            wet.push(row[2 * NL]);
            // Revisit keys always describe this hour. Only presentation may lag.
            let start = if jump || field || second >= delay_s(x, y, max_delay) {
                0
            } else {
                NL
            };
            delivery.push(row[start..start + NL].to_vec());
            row.truncate(NL);
            current.push(row);
        }
        Some(Self {
            tiles,
            current,
            wet,
            delivery,
            valid,
            urgent,
        })
    }

    pub fn advance(
        &self,
        mut shown: Vec<Vec<i64>>,
        players: &[Tile],
        budget: usize,
        cursor: usize,
    ) -> Option<Changes> {
        if shown.len() != self.tiles.len()
            || shown
                .iter()
                .zip(&self.current)
                .any(|(a, b)| a.len() != b.len())
        {
            return None;
        }
        let (indices, cursor) = ease(
            &self.tiles,
            &mut shown,
            &self.delivery,
            &self.valid,
            &self.urgent,
            players,
            budget,
            cursor,
        );
        let changed = indices.into_iter().map(|i| self.tiles[i]).collect();
        let staged = shown
            .into_iter()
            .enumerate()
            .map(|(i, s)| self.valid[i].then(|| (s, self.current[i].clone(), self.wet[i])))
            .collect();
        Some(Changes {
            staged,
            changed,
            cursor,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ordinary_holds_veto_but_cannot_create_teleports() {
        let (order, mask) = coverage(
            vec![(true, vec![(5, 0), (1, 0), (2, 0)]), (false, vec![(5, 0)])],
            vec![(false, vec![(1, 0)]), (true, vec![(4, 0), (2, 0)])],
        );
        assert_eq!(order, [(1, 0), (2, 0), (4, 0), (5, 0)]);
        assert_eq!(mask, [false, true, false, false]);
    }
    #[test]
    fn invalid_and_delayed_tiles() {
        let rows = vec![vec![3, 0, 5, 16], vec![1, 0, 1, 15]];
        let plan = Presentation::prepare::<1>(
            vec![(1, 1), (2, 1)],
            vec![false, true],
            Some(rows),
            0,
            false,
            1200,
        )
        .unwrap();
        assert!(delay_s(1, 1, 1200) > 0);
        let out = plan.advance(vec![vec![0], vec![1]], &[], 2, 7).unwrap();
        assert!(out.changed.is_empty());
        assert_eq!(out.staged, [Some((vec![0], vec![3], 5)), None]);
        assert_eq!(out.cursor, 7);
    }
    #[test]
    fn expired_ignores_budget() {
        let plan =
            Presentation::prepare::<1>(vec![(3, 4)], vec![false], None, 0, false, 1200).unwrap();
        let out = plan.advance(vec![vec![3]], &[], 0, 0).unwrap();
        assert_eq!(out.changed, [(3, 4)]);
        assert_eq!(out.staged, [Some((vec![0], vec![0], 0))]);
    }
}
