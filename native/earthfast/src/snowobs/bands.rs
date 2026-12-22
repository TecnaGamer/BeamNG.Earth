/// The absolute band grid (S-2): row k at k x BAND_M metres, the band of a height the row nearest it.
pub const BAND_M: i32 = 150;

/// The band row (k) of a height: the nearest multiple of BAND_M.
pub fn band_of(z: i32) -> i32 {
    (z + BAND_M / 2).div_euclid(BAND_M)
}

/// A cell's observed snowline for one aspect column of its band counts: the line (m, between rows: the lower edge of a
/// row, k x BAND_M - BAND_M / 2) that misclassifies the fewest pixels (snow below it, bare above it); among equally good
/// lines the middle one (the lower of two). (line m, misclassified, total). All snow: the line below the lowest row;
/// none: above the highest; no pixels: total 0.
pub fn snowline(counts: &[[u32; 4]], k0: i32, col: usize) -> (i32, u32, u32) {
    let n = counts.len();
    let bare: Vec<u32> = counts.iter().map(|r| r[2 * col]).collect();
    let snow: Vec<u32> = counts.iter().map(|r| r[2 * col + 1]).collect();
    let total: u32 = bare.iter().sum::<u32>() + snow.iter().sum::<u32>();
    // the line below row i (i = 0..=n): snow in rows < i are errors, bare in rows >= i are errors
    let mut errs = Vec::with_capacity(n + 1);
    let mut snow_below = 0u32;
    let mut bare_above: u32 = bare.iter().sum();
    for i in 0..=n {
        errs.push(snow_below + bare_above);
        if i < n {
            snow_below += snow[i];
            bare_above -= bare[i];
        }
    }
    // (one class seen only: the line past every row, not somewhere among the rows without pixels)
    let (nb, ns) = (bare.iter().sum::<u32>(), snow.iter().sum::<u32>());
    if total > 0 && ns == 0 {
        return ((k0 + n as i32) * BAND_M - BAND_M / 2, 0, total);
    }
    if total > 0 && nb == 0 {
        return (k0 * BAND_M - BAND_M / 2, 0, total);
    }
    let best = *errs.iter().min().unwrap_or(&0);
    let ties: Vec<usize> = (0..=n).filter(|&i| errs[i] == best).collect();
    let i = ties[(ties.len() - 1) / 2];
    ((k0 + i as i32) * BAND_M - BAND_M / 2, best, total)
}
