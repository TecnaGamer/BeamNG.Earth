//! Beck et al. (2023), 1991–2020 Köppen-Geiger classes, CC BY 4.0.
//! Coastal votes are resolved at build time. The index and runs are
//! read-only executable data, accessed on demand without a runtime grid.

/// For the greeting of every session whose replies carry a class.
pub const CREDIT: &str = "Climate: Beck et al. (2023), Köppen-Geiger, CC BY 4.0 (coastal votes)";

const OFFSETS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/koppen-offsets.bin"));
const RUNS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/koppen-runs.bin"));

/// Preserve climate.py's division by 0.1 at cell boundaries.
pub fn class(lat: f64, lon: f64) -> u8 {
    let y = (((90. - lat) / 0.1) as usize).min(1799);
    let x = ((lon + 180.).rem_euclid(360.) / 0.1) as usize % 3600;
    let group = 2 * y + x / 1800;
    let offset = |i| u32::from_le_bytes(OFFSETS.as_chunks::<4>().0[i]) as usize;
    let runs = &RUNS.as_chunks::<2>().0[offset(group)..offset(group + 1)];
    let column = (x % 1800) as u16;
    let index = runs.partition_point(|&word| u16::from_le_bytes(word) >> 5 <= column);
    runs[index][0] & 31
}

pub fn regime(lat: f64, lon: f64) -> i64 {
    crate::snow::regime_of_koppen(i64::from(class(lat, lon)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coast_votes_wrap_and_choose_lowest_tied_class() {
        // Both sites on the meridian are sea pixels. The first ties 6
        // with 7, the second ties 6 with 8.
        assert_eq!(class(38.25, -0.05), 6);
        assert_eq!(class(38.35, 0.05), 6);
        assert_eq!(class(71.85, -179.95), 29);
        assert_eq!(class(71.85, 180.05), 29);
        assert_eq!(class(90., 0.), 0);
        assert_eq!(class(-90., 180.), 30);
    }

    #[test]
    fn regimes_use_site_class() {
        assert_eq!(regime(0., 0.), 0);
        assert_eq!(regime(37.75, -122.42), 1);
        assert_eq!(regime(41.88, -87.62), 2);
        assert_eq!(regime(-90., 0.), 4);
    }

    /// climate.koppen_at of the Python server, one digit to base 31 for each place:
    /// 657 on the sea, 34 voted by a coast, and every tenth at the date line.
    const PLACES: &str = "\
        uu00403450t0u0000005000u0000000nt0u0003100qr0u00700007o0u000100e0t0u0000101fr0u00000340tu0000000000r\
        0u0040245000u0000004000u00000007ttu0003100qg0u0g000005s0uu00004e0r0uu000203er0000000260ft000000000qr\
        0u004014t0ttu00000070r0000000007ttuu003200p00u00000005r0uu0000400r00u0003037q0000000000ft000000000qr\
        0u007114t0rtu00000000r0u000000050tuu003300p0uu00000005n00u0000400j00u0000008qr0u000000000000000000qr\
        0u000114t00uuu0000000r0u000000050tuu002300p00000001007n00u0000400r00u0000008qj0u000000000000000100qr\
        0u000016t00uuu0000000q0u000300050t0u00e300p000u0000008mj0u0000600q00u0000008qr0u000000000tu0003100er\
        0u000013b00uuu0000000qt0u00600070t0u00e3007000u0000007mr0u0000610q00u00000387r0u0000000000u0000000er\
        0u000013b00u0u0000000qr0u00601070t0u00eb0070r0u0001008mrtu0000320q0tu00000045r0u0000000000u00000000r\
        00000013b00u0u0000000qr0u006020m0r0u00eb0070r0ut000004lrtuu000300q00u00000047r0u00000000t0000000000q\
        t00000t0300u0u0000000qr0u006020n0rtuu0e60040r0u0000004lr0uu000300pf0u0000004700000000000r0000003008r\
    ";

    #[test]
    fn a_thousand_places_have_the_python_servers_class() {
        assert_eq!(PLACES.len(), 1000);
        for (i, want) in PLACES.chars().enumerate() {
            let n = i as i32;
            let lat = f64::from(n * 1618 % 18001 - 9000) / 100.;
            let mut lon = f64::from(n * 7919 % 36001 - 18000) / 100.;
            if n % 10 == 0 {
                let side = if n % 20 == 0 { -180. } else { 180. };
                lon = side - f64::from(n % 7 - 3) / 50.;
            }
            let want = want.to_digit(31).unwrap() as u8;
            assert_eq!(class(lat, lon), want, "{lat} {lon}");
        }
        // The same place, counted from the other side.
        assert_eq!((class(65.1, 179.75), class(65.1, -180.25)), (19, 19));
    }
}
