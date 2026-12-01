use wxsky_frames::{dither_ranks, equalised_noise_rank, DitherScale, DITHER_COLS, DITHER_ROWS};

const SCALES: [DitherScale; 3] = [
    DitherScale::Cumulus,
    DitherScale::Stratocumulus,
    DitherScale::Stratus,
];

#[test]
fn equalised_value_noise_preserves_every_fraction_within_one_percentage_point() {
    // Disjoint from the EQ calibration window. At the largest scale, this
    // covers 64 × 64 knot squares, so correlated pixels still span many knots.
    let range = -1024..1024;
    let total = (range.len() as u64).pow(2);
    assert!(total >= 10_000);

    for scale in SCALES {
        let mut histogram = [0_u64; 250];
        for row in range.clone() {
            for col in range.clone() {
                histogram[usize::from(equalised_noise_rank(row, col, scale))] += 1;
            }
        }

        let mut cloudy = 0;
        let mut max_error = 0;
        for (fraction, count) in histogram.into_iter().chain([0]).enumerate() {
            let error = (cloudy * 250_u64).abs_diff(fraction as u64 * total);
            assert!(
                error * 100 <= total * 250,
                "{scale:?} f={fraction}: {cloudy}/{total} cloudy"
            );
            max_error = max_error.max(error);
            cloudy += count;
        }
        let ppm = max_error * 1_000_000 / (total * 250);
        println!("{scale:?}: maximum coverage error {ppm} ppm over {total} samples");
    }
}

const HEIGHT: usize = 300;
const WIDTH: usize = 500;
const START_ROW: i32 = -150;
const START_COL: i32 = -250;
const AXES: [(usize, usize); 2] = [(0, 1), (1, 0)];

#[derive(Default)]
struct PairCounts {
    agree: u64,
    total: u64,
}

fn half_coverage_mask(scale: DitherScale) -> Vec<bool> {
    (START_ROW..START_ROW + HEIGHT as i32)
        .flat_map(|row| {
            (START_COL..START_COL + WIDTH as i32)
                .map(move |col| equalised_noise_rank(row, col, scale) < 125)
        })
        .collect()
}

fn lag_one_agreement(mask: &[bool], dy: usize, dx: usize) -> [PairCounts; 2] {
    let mut counts = [PairCounts::default(), PairCounts::default()];
    for row in 0..HEIGHT - dy {
        for col in 0..WIDTH - dx {
            let target_row = row + dy;
            let target_col = col + dx;
            let boundary = (dx == 1
                && (START_COL + target_col as i32).rem_euclid(DITHER_COLS) == 0)
                || (dy == 1 && (START_ROW + target_row as i32).rem_euclid(DITHER_ROWS) == 0);
            let counts = &mut counts[usize::from(boundary)];
            counts.total += 1;
            counts.agree +=
                u64::from(mask[row * WIDTH + col] == mask[target_row * WIDTH + target_col]);
        }
    }
    counts
}

#[test]
fn half_coverage_has_positive_lag_one_correlation_on_both_axes() {
    for scale in SCALES {
        let mask = half_coverage_mask(scale);
        for (dy, dx) in AXES {
            let [interior, boundary] = lag_one_agreement(&mask, dy, dx);
            let agree = interior.agree + boundary.agree;
            let pairs = interior.total + boundary.total;
            assert!(agree * 4 >= pairs * 3, "{scale:?} lag ({dy}, {dx})");
        }
    }
}

#[test]
fn half_coverage_agrees_across_placement_cell_boundaries_on_both_axes() {
    for scale in SCALES {
        let mask = half_coverage_mask(scale);
        for (dy, dx) in AXES {
            let [interior, boundary] = lag_one_agreement(&mask, dy, dx);
            assert!(interior.total > 0 && boundary.total > 0);
            let comparison = format!(
                "{scale:?} lag ({dy}, {dx}): boundary {}/{}, interior {}/{}",
                boundary.agree, boundary.total, interior.agree, interior.total
            );
            println!("{comparison}");
            // boundary agreement + 0.1 >= interior agreement, by cross-multiplication.
            assert!(
                (10 * boundary.agree + boundary.total) * interior.total
                    >= 10 * interior.agree * boundary.total,
                "{comparison}"
            );
        }
    }
}

#[test]
fn point_queries_match_cell_samples_at_signed_coordinate_limits() {
    for scale in SCALES {
        for (row, col) in [(-1, -1), (i32::MIN, i32::MAX), (i32::MAX, i32::MIN)] {
            let index = row.rem_euclid(DITHER_ROWS) * DITHER_COLS + col.rem_euclid(DITHER_COLS);
            let ranks = dither_ranks(row, col, scale);
            assert_eq!(equalised_noise_rank(row, col, scale), ranks[index as usize]);
            assert!(ranks.into_iter().all(|rank| rank < 250));
        }
    }
}
