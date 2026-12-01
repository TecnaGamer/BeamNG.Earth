use wxsky_frames::{dither_rank, dither_ranks, DitherScale, DITHER_COLS, DITHER_ROWS};

const SCALES: [DitherScale; 3] = [
    DitherScale::Cumulus,
    DitherScale::Stratocumulus,
    DitherScale::Stratus,
];
const HEIGHT: usize = 80;
const WIDTH: usize = 125;

#[test]
fn equalised_value_noise_preserves_every_fraction_over_10000_world_samples() {
    for scale in SCALES {
        let mut histogram = [0; 250];
        for row in (-20..60).step_by(DITHER_ROWS as usize) {
            for col in (-50..75).step_by(DITHER_COLS as usize) {
                let mut ranks = dither_ranks(row, col, scale);
                ranks.sort_unstable();
                assert!(ranks.into_iter().eq(0..250), "{scale:?} ({row}, {col})");
                for rank in ranks {
                    histogram[usize::from(rank)] += 1;
                }
            }
        }
        assert_eq!(histogram.iter().sum::<usize>(), HEIGHT * WIDTH);
        for fraction in 0..=250 {
            let cloudy = histogram[..fraction].iter().sum::<usize>();
            assert_eq!(cloudy * 250, fraction * HEIGHT * WIDTH, "{scale:?}");
        }
    }
}

#[test]
fn half_coverage_has_positive_lag_one_correlation_on_both_axes() {
    for scale in SCALES {
        let mut mask = [[false; WIDTH]; HEIGHT];
        for row in (0..HEIGHT).step_by(DITHER_ROWS as usize) {
            for col in (0..WIDTH).step_by(DITHER_COLS as usize) {
                let ranks = dither_ranks(row as i32 - 20, col as i32 - 50, scale);
                for (dy, ranks) in ranks.chunks_exact(DITHER_COLS as usize).enumerate() {
                    for (dx, &rank) in ranks.iter().enumerate() {
                        mask[row + dy][col + dx] = rank < 125;
                    }
                }
            }
        }
        for (dy, dx) in [(0, 1), (1, 0)] {
            let mut agree = 0;
            for row in 0..HEIGHT - dy {
                for col in 0..WIDTH - dx {
                    agree += usize::from(mask[row][col] == mask[row + dy][col + dx]);
                }
            }
            let pairs = (HEIGHT - dy) * (WIDTH - dx);
            // With balanced coverage, 75% agreement gives a mean lag-1
            // product of 0.5 when cloudy and clear are coded as +1 and -1.
            println!("{scale:?} lag ({dy}, {dx}): {agree}/{pairs} agree");
            assert!(agree * 4 >= pairs * 3, "{scale:?} lag ({dy}, {dx})");
        }
    }
}

#[test]
fn point_queries_use_the_same_cell_at_signed_coordinate_limits() {
    for scale in SCALES {
        for (row, col) in [(-1, -1), (i32::MIN, i32::MAX), (i32::MAX, i32::MIN)] {
            let index = row.rem_euclid(DITHER_ROWS) * DITHER_COLS + col.rem_euclid(DITHER_COLS);
            let ranks = dither_ranks(row, col, scale);
            assert_eq!(dither_rank(row, col, scale), ranks[index as usize]);
            assert!(ranks.into_iter().all(|rank| rank < 250));
        }
    }
    let scale = DitherScale::Stratus;
    assert_eq!(dither_ranks(-10, -25, scale), dither_ranks(-1, -1, scale));
    assert_ne!(dither_ranks(-1, -1, scale), dither_ranks(0, 0, scale));
}
