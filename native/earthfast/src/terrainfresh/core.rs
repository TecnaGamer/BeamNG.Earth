//! Match the full BC7 mip chain and the game's cache time rule.
use std::{
    fs::File,
    io::Read,
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

pub fn expected_size(mut side: u32) -> Option<u64> {
    if side == 0 {
        return None;
    }
    let mut size = 148_u64;
    loop {
        let blocks = u64::from(side).div_ceil(4);
        size = size.checked_add((blocks * blocks).checked_mul(16)?)?;
        if side == 1 {
            return Some(size);
        }
        side /= 2;
    }
}

// Match the Python stat adapter's separate integral and fractional seconds.
// Combining nanoseconds first loses precision at today's epoch times.
fn timestamp(time: SystemTime) -> f64 {
    match time.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_secs() as f64 + f64::from(d.subsec_nanos()) / 1e9,
        Err(e) => {
            let d = e.duration();
            if d.subsec_nanos() == 0 {
                return -(d.as_secs() as f64);
            }
            -(d.as_secs() as f64) - 1.0 + f64::from(1_000_000_000 - d.subsec_nanos()) / 1e9
        }
    }
}

pub fn fresh(path: &Path, side: u32, newest: f64) -> bool {
    let Some(size) = expected_size(side) else {
        return false;
    };
    let Ok(meta) = std::fs::metadata(path) else {
        return false;
    };
    if meta.len() != size || !meta.is_file() {
        return false;
    }
    let Ok(mtime) = meta.modified() else {
        return false;
    };
    if timestamp(mtime) < newest {
        return false;
    }
    let Ok(mut file) = File::open(path) else {
        return false;
    };
    let mut header = [0u8; 20];
    file.read_exact(&mut header).is_ok()
        && &header[..4] == b"DDS "
        && header[12..16] == side.to_le_bytes()
        && header[16..20] == side.to_le_bytes()
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sizes() {
        assert_eq!(expected_size(0), None);
        assert_eq!(expected_size(1), Some(164));
        assert_eq!(expected_size(7), Some(244));
        assert_eq!(expected_size(1024), Some(1398276));
        assert_eq!(expected_size(u32::MAX), None);
    }
    #[test]
    fn times() {
        use std::time::Duration;
        let d = Duration::new(1, 250_000_000);
        assert_eq!(timestamp(UNIX_EPOCH + d), 1.25);
        assert_eq!(timestamp(UNIX_EPOCH - d), -1.25);
    }
}
