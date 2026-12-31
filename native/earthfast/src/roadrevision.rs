//! Road weather cache identity. The caller owns the clock, terrain and forecasts.
use sha2::{Digest, Sha256};

pub(super) mod py;

const RETRY_S: f64 = 30.0;

fn ready(now: f64, retry_at: Option<f64>) -> bool {
    !retry_at.is_some_and(|deadline| now < deadline)
}

fn reference(height: f64, complete: bool) -> (i64, bool) {
    if height.is_finite() {
        (height.round_ties_even() as i64, complete)
    } else {
        (0, false)
    }
}

fn latitude(lat: f64) -> i64 {
    (lat * 100.).round_ties_even() as i64
}

/// Hash every column in every hour, including the forecast after the
/// evaluation row. Values arrive in logical row order and native byte order.
fn fingerprint(records: &[i32]) -> [u8; 32] {
    #[cfg(target_endian = "little")]
    {
        Sha256::digest(bytemuck::cast_slice::<i32, u8>(records)).into()
    }
    #[cfg(target_endian = "big")]
    {
        let mut hash = Sha256::new();
        for word in records {
            hash.update(word.to_le_bytes());
        }
        hash.finalize().into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn little_endian_including_missing_and_future_rows() {
        let mut values = [1, i32::MIN, -2, 5];
        let bytes = [1_u8, 0, 0, 0, 0, 0, 0, 128, 254, 255, 255, 255, 5, 0, 0, 0];
        let before = fingerprint(&values);
        assert_eq!(before, <[u8; 32]>::from(Sha256::digest(bytes)));
        values[3] += 1;
        assert_ne!(before, fingerprint(&values));
    }

    #[test]
    fn retry_opens_at_deadline() {
        assert!(ready(0., None));
        assert!(!ready(30.5, Some(1. + RETRY_S)));
        assert!(ready(31., Some(1. + RETRY_S)));
    }

    #[test]
    fn terrain_and_cell_ties() {
        assert_eq!(reference(2000.5, false), (2000, false));
        assert_eq!(reference(-1.5, true), (-2, true));
        assert_eq!(reference(f64::INFINITY, true), (0, false));
        assert_eq!(latitude(-34.125), -3412);
    }
}
