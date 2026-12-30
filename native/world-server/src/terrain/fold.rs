//! Reduce unpainted WorldCover layers before creating the material table.
//! The civil/road paint stage would require a separate painted-sample mask.
use std::collections::VecDeque;

const HOLE: u8 = 255;
const GRASS: u8 = 1;
const DUSTY: u8 = 2;
const LOOSE: u8 = 3;
const ROCK: u8 = 4;
const SNOW: u8 = 5;
const LAWN: u8 = 8;
const DIRT: u8 = 15;
const FOREST: u8 = 16;
const DRY_GRASS: u8 = 17;
const CROP: u8 = 18;
const SAND: u8 = 19;
const BUSH: u8 = 20;

// Tie order matters both here and in the source scan for the fill below.
const ELIGIBLE: [u8; 10] = [
    GRASS, LAWN, DUSTY, ROCK, SNOW, FOREST, DRY_GRASS, CROP, SAND, BUSH,
];
const CAP: u32 = 9;

fn bit(id: u8) -> u32 {
    1 << id
}

// The material list reserves replacement slots for the photo pass.
fn listed(mut live: u32) -> u32 {
    if live & bit(LAWN) != 0 {
        live |= bit(DIRT);
    }
    if live & bit(SNOW) != 0 {
        live |= bit(LOOSE);
    }
    live
}

/// Fold an unpainted square of global material IDs in place. The caller
/// supplies the pre-hole map and decides whether layer folding is enabled.
pub fn fold(ids: &mut [u8], side: usize, square: f64) {
    assert!((2..=2048).contains(&side) && matches!(square, 1.0 | 2.0));
    assert_eq!(ids.len(), side * side);
    let mut counts = [0usize; 256];
    for &id in ids.iter() {
        counts[id as usize] += 1;
    }
    let mut live = 0;
    for id in 0..=BUSH {
        if counts[id as usize] != 0 {
            live |= bit(id);
        }
    }
    let mut drop = rare(ids, side, square, &counts);
    live &= !drop;

    if listed(live).count_ones() > CAP {
        let mut replacements: [u8; 256] = std::array::from_fn(|i| i as u8);
        let mut changed = false;
        // The only look-alike pairs in the unpainted classifier's output.
        for (from, to) in [(DRY_GRASS, GRASS), (CROP, DIRT), (FOREST, GRASS)] {
            let now = listed(live);
            if now.count_ones() <= CAP {
                break;
            }
            if now & bit(from) != 0 && now & bit(to) != 0 {
                replacements[from as usize] = to;
                live &= !bit(from);
                changed = true;
            }
        }
        if changed {
            for id in ids.iter_mut() {
                *id = replacements[*id as usize];
            }
        }
        // Use the original frequencies, including layers just merged.
        let mut rest = ELIGIBLE;
        rest.sort_by_key(|&id| counts[id as usize]);
        for id in rest {
            if listed(live).count_ones() <= CAP {
                break;
            }
            if counts[id as usize] != 0 {
                drop |= bit(id);
                live &= !bit(id);
            }
        }
    }
    if drop != 0 {
        let mut removed = [false; 256];
        for id in ELIGIBLE {
            removed[id as usize] = drop & bit(id) != 0;
        }
        fill(ids, side, &removed);
    }
}

// A material covering at most 1% can be folded if its core is at most
// 256 m². Core samples see only their own material within a clipped
// square of radius 2 m. Count only candidates that could exceed the cap.
fn rare(ids: &[u8], n: usize, square: f64, counts: &[usize; 256]) -> u32 {
    let limit = (0.01 * n as f64 * n as f64) as usize;
    let max_core = (256. / (square * square)) as usize;
    let r = (2. / square) as usize;
    let mut drop = 0;
    let mut check = [false; 256];
    for id in ELIGIBLE {
        let count = counts[id as usize];
        if count != 0 && count <= limit {
            drop |= bit(id);
            check[id as usize] = count > max_core;
        }
    }
    if !check.contains(&true) {
        return drop;
    }
    let mut core = [0usize; 256];
    for (i, &id) in ids.iter().enumerate() {
        let k = id as usize;
        if !check[k] {
            continue;
        }
        let (y, x) = (i / n, i % n);
        let start = x.saturating_sub(r);
        let end = (x + r + 1).min(n);
        if (y.saturating_sub(r)..(y + r + 1).min(n))
            .all(|row| ids[row * n + start..row * n + end].iter().all(|&v| v == id))
        {
            core[k] += 1;
            if core[k] > max_core {
                drop &= !bit(id);
                check[k] = false;
            }
        }
    }
    drop
}

fn neighbours(i: usize, n: usize) -> impl Iterator<Item = usize> {
    let (y, x) = (i / n, i % n);
    const STEPS: [(isize, isize); 8] = [
        (0, 1),
        (1, 0),
        (0, -1),
        (-1, 0),
        (1, 1),
        (1, -1),
        (-1, 1),
        (-1, -1),
    ];
    STEPS.into_iter().filter_map(move |(dy, dx)| {
        let (row, col) = (y.wrapping_add_signed(dy), x.wrapping_add_signed(dx));
        (row < n && col < n).then(|| row * n + col)
    })
}

fn fill(ids: &mut [u8], n: usize, removed: &[bool; 256]) {
    // A bit per sample deduplicates boundary sources in scan order. Avoid
    // collecting and sorting up to eight source indices per removed pixel.
    let mut sources = vec![0u64; ids.len().div_ceil(64)];
    for (i, &id) in ids.iter().enumerate() {
        if removed[id as usize] {
            for j in neighbours(i, n) {
                if ids[j] != HOLE && !removed[ids[j] as usize] {
                    sources[j / 64] |= 1u64 << (j % 64);
                }
            }
        }
    }
    let mut queue = VecDeque::<u32>::new();
    let mut expand = |i: usize, queue: &mut VecDeque<u32>| {
        for j in neighbours(i, n) {
            if removed[ids[j] as usize] {
                // Assigning a retained ID doubles as the visited mark.
                ids[j] = ids[i];
                queue.push_back(j as u32);
            }
        }
    };
    for (word, mut bits) in sources.into_iter().enumerate() {
        while bits != 0 {
            expand(64 * word + bits.trailing_zeros() as usize, &mut queue);
            bits &= bits - 1;
        }
    }
    while let Some(i) = queue.pop_front() {
        expand(i as usize, &mut queue);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn share_and_clipped_area_are_inclusive() {
        for (n, square, start, limit) in [
            (20, 2., 0, 2),    // 4/400 samples
            (256, 2., 0, 9),   // clipped corner: 8×8 core
            (256, 1., 16, 20), // interior: 16×16 core
        ] {
            for width in [limit, limit + 1] {
                let mut ids = vec![DIRT; n * n];
                for y in start..start + width {
                    ids[y * n + start..y * n + start + width].fill(ROCK);
                }
                fold(&mut ids, n, square);
                let count = ids.iter().filter(|&&id| id == ROCK).count();
                assert_eq!(count, if width == limit { 0 } else { width * width });
            }
        }
    }

    #[test]
    fn ties_follow_seed_order_across_multiple_steps() {
        let mut ids = vec![DIRT; 50 * 50];
        for row in ids.as_chunks_mut::<50>().0 {
            row[..25].fill(LOOSE);
        }
        for y in 1..=5 {
            ids[y * 50 + 24..y * 50 + 29].fill(ROCK);
        }
        fold(&mut ids, 50, 2.);
        for (y, loose) in [2, 3, 3, 3, 2].into_iter().enumerate() {
            let start = (y + 1) * 50 + 24;
            assert_eq!(
                ids[start..start + 5],
                [
                    LOOSE,
                    LOOSE,
                    if loose == 3 { LOOSE } else { DIRT },
                    DIRT,
                    DIRT
                ]
            );
        }
    }

    #[test]
    fn reserves_slots_before_merging_and_breaks_count_ties_stably() {
        // Dev block_fold: lawn reserves dirt, which lets crop merge into
        // that slot. Grass is folded first among the equal-size layers.
        let line = [1, 2, 3, 4, 5, 6, 8, 16, 17, 18, 19, 20];
        let mut ids = line.repeat(12);
        fold(&mut ids, 12, 2.);
        assert_eq!(ids, [2, 2, 3, 4, 5, 6, 8, 8, 15, 15, 19, 20].repeat(12));
    }

    #[test]
    fn holes_block_propagation_and_dirt_is_never_folded() {
        let mut ids = vec![HOLE; 20 * 20];
        ids[0] = ROCK;
        ids[399] = DIRT;
        let isolated = ids.clone();
        fold(&mut ids, 20, 1.);
        assert_eq!(ids, isolated);
        ids.fill(GRASS);
        ids[0] = DIRT;
        fold(&mut ids, 20, 1.);
        assert_eq!(ids[0], DIRT);
    }
}
