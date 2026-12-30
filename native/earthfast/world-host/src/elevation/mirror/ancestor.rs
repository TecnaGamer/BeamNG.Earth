//! Expand the requested part of a ground-filtered ancestor in its own
//! allocation. Match dem_ancestor's f64 interpolation and f32 store.
use super::local::SIDE;

#[derive(PartialEq)]
pub(super) struct Plan {
    pub source: u32,
    pub target: u32,
    pub x: i64,
    pub y: i64,
}

impl Plan {
    pub(super) fn apply(&self, tile: &mut [f32]) {
        let (mut depth, mut x, mut y) = (self.target - self.source, self.x, self.y);
        // dev asks for the z15 tile as loaded, including its own fallback.
        // Do not collapse the two interpolations or move the f32 rounding.
        if self.target == 16 && depth > 1 {
            expand(tile, depth - 1, x >> 1, y >> 1);
            depth = 1;
            x &= 1;
            y &= 1;
        }
        expand(tile, depth, x, y);
    }
}

fn expand(tile: &mut [f32], depth: u32, x: i64, y: i64) {
    debug_assert_eq!(tile.len(), SIDE * SIDE);
    debug_assert!((1..=3).contains(&depth));
    let scale = 1i64 << depth;
    let axis = |q: i64, i: usize| {
        let start = (q.rem_euclid(scale) as f64 * SIDE as f64) / scale as f64;
        let v = (start + ((i as f64 + 0.5) / scale as f64 - 0.5)).clamp(0., (SIDE - 1) as f64);
        let k = (v as usize).min(SIDE - 2);
        (k, v - k as f64)
    };
    let cols: [_; SIDE] = std::array::from_fn(|i| axis(x, i));
    // The lower source row index advances by at most one per output
    // row. Before the crossing it is >= the destination row, after it
    // the upper index is <= the destination. Walk inward from both ends.
    // Both halves may need the pivot row, so defer its store until last.
    let pivot = (0..SIDE).rfind(|&i| axis(y, i).0 >= i).unwrap();
    let mut deferred = [0f32; SIDE];
    let mut rows = [[0f64; SIDE]; 2];
    let mut tags = [usize::MAX; 2];
    for r in (0..=pivot).chain((pivot + 1..SIDE).rev()) {
        let (v, fy) = axis(y, r);
        for j in [v, v + 1] {
            let slot = j % 2;
            if tags[slot] != j {
                let input = &tile[j * SIDE..(j + 1) * SIDE];
                for (out, &(u, fx)) in rows[slot].iter_mut().zip(&cols) {
                    *out = f64::from(input[u]) * (1. - fx) + f64::from(input[u + 1]) * fx;
                }
                tags[slot] = j;
            }
        }
        let dest = if r == pivot {
            &mut deferred[..]
        } else {
            &mut tile[r * SIDE..(r + 1) * SIDE]
        };
        let (a, b) = (&rows[v % 2], &rows[(v + 1) % 2]);
        for i in 0..SIDE {
            dest[i] = (a[i] * (1. - fy) + b[i] * fy) as f32;
        }
    }
    tile[pivot * SIDE..(pivot + 1) * SIDE].copy_from_slice(&deferred);
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    // earthfast 703 on 8c09ea1. Hash every float, including the clamped
    // edges and the meeting point of the in-place passes.
    fn check(depth: u32, expected: &str) {
        let input: Vec<f32> = (0..SIDE * SIDE)
            .map(|i| {
                let (x, y) = (i % SIDE, i / SIDE);
                if (x + 3 * y).is_multiple_of(17) {
                    1. / 256.
                } else {
                    (((x * 17 + y * 29) % 65535) as i32 - 32000) as f32 / 256.
                }
            })
            .collect();
        let mut hash = Sha256::new();
        let mut row = [0u8; SIDE * 4];
        for y in 0..1 << depth {
            for x in 0..1 << depth {
                let mut tile = input.clone();
                Plan {
                    source: 12,
                    target: 12 + depth,
                    x,
                    y,
                }
                .apply(&mut tile);
                for samples in tile.as_chunks::<SIDE>().0 {
                    for (bytes, value) in row.as_chunks_mut::<4>().0.iter_mut().zip(samples) {
                        bytes.copy_from_slice(&value.to_le_bytes());
                    }
                    hash.update(row);
                }
            }
        }
        assert_eq!(format!("{:x}", hash.finalize()), expected);
    }
    #[test]
    fn adjacent_quadrants_match_dev() {
        check(
            1,
            "6ccfd4a6d4aa5f8695bb603d5984f60c4eea546b8c35d9115908f065b24cfa50",
        );
    }
    #[test]
    #[ignore = "336 full rasters, run with cargo test --release --lib deeper_offsets -- --ignored"]
    fn deeper_offsets_match_dev() {
        check(
            2,
            "e3c269fc1f9e55d2fa22ce00cb2cc2768fad4d13e8d178154efbfed8d851f8e6",
        );
        check(
            3,
            "d6252d77afa26792a43094eb38aaa3c595b2db13a77670470a72d84ac383cc87",
        );
        check(
            4,
            "2b3edc5e321fee4c926138c7f12aee5cb9a8a876fb47337fb4141ce472d7cab4",
        );
    }
}
