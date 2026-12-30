pub const SCALE: f64 = 10_000.;
pub const ROWS: usize = 180 * 16;
pub fn band(lat: f64) -> usize {
    (((lat + 90.) * 16.) as usize).min(ROWS - 1)
}
