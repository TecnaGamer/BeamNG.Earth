const EQ_BITS: u32 = 12;
pub(super) const EQ_BINS: usize = 1 << EQ_BITS;

pub(super) fn bin(value: u32) -> usize {
    (value >> (u32::BITS - EQ_BITS)) as usize
}

fn mix(mut value: u32) -> u32 {
    value ^= value >> 16;
    value = value.wrapping_mul(0x7feb_352d);
    value ^= value >> 15;
    value = value.wrapping_mul(0x846c_a68b);
    value ^ (value >> 16)
}

pub(super) fn value_noise(row: i64, col: i64, scale: i64) -> u32 {
    let corner_row = row.div_euclid(scale) as u32;
    let corner_col = col.div_euclid(scale) as u32;
    let dy = row.rem_euclid(scale) as u64;
    let dx = col.rem_euclid(scale) as u64;
    let span = scale as u64;
    let corner = |r, c| u64::from(mix(r ^ mix(c ^ 0xa511_e9b3)));
    let east = corner_col.wrapping_add(1);
    let south = corner_row.wrapping_add(1);
    let north_value = (span - dx) * corner(corner_row, corner_col) + dx * corner(corner_row, east);
    let south_value = (span - dx) * corner(south, corner_col) + dx * corner(south, east);
    let area = span * span;
    (((span - dy) * north_value + dy * south_value + area / 2) / area) as u32
}
