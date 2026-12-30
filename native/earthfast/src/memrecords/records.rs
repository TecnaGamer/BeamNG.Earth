//! Memory table protocol shared by the watchdog and pool processes.
//! Readers work on copies. A claim is best effort, with a second read to
//! detect a competing writer, just like the server's other worker tables.
pub const READINGS: usize = 64;
pub const RETIREMENTS: usize = 16;
pub const WATCH: usize = READINGS;
pub const FIRST_RETIREMENT: usize = WATCH + 1;
pub const WIDTH: usize = 24;
pub type Row = [u8; WIDTH];

fn long(row: &Row, at: usize) -> i64 {
    i64::from_le_bytes(row[at..at + 8].try_into().unwrap())
}

fn double(row: &Row, at: usize) -> f64 {
    f64::from_le_bytes(row[at..at + 8].try_into().unwrap())
}

fn row(id: i64, value: [u8; 8], time: f64) -> Row {
    let mut out = [0; WIDTH];
    out[..8].copy_from_slice(&id.to_le_bytes());
    out[8..16].copy_from_slice(&value);
    out[16..].copy_from_slice(&time.to_le_bytes());
    out
}

pub trait Table {
    fn read(&self, slot: usize) -> Option<Row>;
    fn write(&mut self, slot: usize, data: Row) -> Option<()>;
}

pub fn publish(
    table: &mut impl Table,
    slot: &mut Option<usize>,
    pid: i64,
    mb: impl Fn() -> Option<f64>,
    now: f64,
    fresh: f64,
) -> Option<()> {
    if let Some(k) = *slot {
        if long(&table.read(k)?, 0) == pid {
            return table.write(k, row(pid, mb()?.to_le_bytes(), now));
        }
        *slot = None;
    }
    let start = pid.rem_euclid(READINGS as i64) as usize;
    for i in 0..READINGS {
        let k = (start + i) % READINGS;
        let old = table.read(k)?;
        let owner = long(&old, 0);
        if owner == 0 || owner == pid || now - double(&old, 16) > fresh {
            table.write(k, row(pid, mb()?.to_le_bytes(), now))?;
            if long(&table.read(k)?, 0) == pid {
                *slot = Some(k);
                return table.write(k, row(pid, mb()?.to_le_bytes(), now));
            }
        }
    }
    None
}

pub fn total(bytes: &[u8], now: f64, fresh: f64) -> (f64, usize) {
    let Some(readings) = bytes.get(..READINGS * WIDTH) else {
        return (0., 0);
    };
    let mut sum = 0.;
    let mut count = 0;
    for chunk in readings.chunks_exact(WIDTH) {
        let r = chunk.try_into().unwrap();
        if long(r, 0) != 0 && now - double(r, 16) <= fresh {
            sum += double(r, 8);
            count += 1;
        }
    }
    (sum, count)
}

pub fn ask(table: &mut impl Table, request: impl FnOnce() -> Option<(f64, f64)>) -> Option<()> {
    let epoch = long(&table.read(WATCH)?, 0);
    let (target, now) = request()?;
    let Some(next) = epoch.checked_add(1) else {
        // struct.pack_into clears the destination before converting its fields.
        table.write(WATCH, [0; WIDTH])?;
        return None;
    };
    table.write(WATCH, row(next, target.to_le_bytes(), now))
}

// An absent integer here means a successfully converted integer that
// overflowed its signed wire field. Conversion errors precede the write.
pub fn retire(
    table: &mut impl Table,
    cursor: usize,
    pid: Option<i64>,
    birth: Option<i64>,
    now: f64,
) -> Option<()> {
    let k = FIRST_RETIREMENT + cursor % RETIREMENTS;
    let data = match (pid, birth) {
        (Some(p), Some(b)) => row(p, b.to_le_bytes(), now),
        (Some(p), None) => row(p, [0; 8], 0.),
        _ => [0; WIDTH],
    };
    table.write(k, data)?;
    pid.and(birth).map(|_| ())
}

fn pending(data: &[u8], pid: i64, birth: i64) -> bool {
    let Some(rows) = data.get(FIRST_RETIREMENT * WIDTH..) else {
        return false;
    };
    rows.chunks_exact(WIDTH).take(RETIREMENTS).any(|bytes| {
        let r = bytes.try_into().unwrap();
        long(r, 0) == pid && long(r, 8) == birth
    })
}

/// A worker remembers a match across cooldowns, even after the ring wraps.
pub fn requested(data: &[u8], identity: Option<(i64, Option<i64>, bool, bool)>) -> bool {
    match identity {
        Some((pid, Some(birth), false, held)) => held || pending(data, pid, birth),
        _ => false,
    }
}

pub fn asked(data: &[u8], seen: &mut i64, mb: f64, floor: f64, retired: bool) -> Option<String> {
    if let Some(bytes) = data.get(WATCH * WIDTH..FIRST_RETIREMENT * WIDTH) {
        let header: &Row = bytes.try_into().unwrap();
        let epoch = long(header, 0);
        if epoch > *seen {
            // Even workers below the requested threshold consume the epoch.
            *seen = epoch;
            let target = double(header, 8);
            if !(mb < floor.max(target)) {
                return Some(format!(
                    "the server over its memory limit, this process over {target:.0} MB"
                ));
            }
        }
    }
    if retired && !(mb < floor) {
        return Some("its pool replaced: it finishes its jobs and exits".into());
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Rows {
        data: [Row; FIRST_RETIREMENT + RETIREMENTS],
        race: bool,
    }
    impl Table for Rows {
        fn read(&self, slot: usize) -> Option<Row> {
            self.data.get(slot).copied()
        }
        fn write(&mut self, slot: usize, data: Row) -> Option<()> {
            self.data[slot] = if self.race {
                self.race = false;
                row(911, 50f64.to_le_bytes(), 500.)
            } else {
                data
            };
            Some(())
        }
    }
    fn empty() -> Rows {
        Rows {
            data: [[0; WIDTH]; FIRST_RETIREMENT + RETIREMENTS],
            race: false,
        }
    }

    #[test]
    fn lost_claim_wraps_and_rechecks_the_cached_owner() {
        let mut t = empty();
        t.race = true;
        let mut slot = None;
        publish(&mut t, &mut slot, 63, || Some(2.), 500., 120.).unwrap();
        assert_eq!(slot, Some(0));
        assert_eq!(total(t.data.as_flattened(), 620., 120.), (52., 2));
        assert_eq!(total(t.data.as_flattened(), 620.01, 120.), (0., 0));
        t.data[0] = t.data[63];
        publish(&mut t, &mut slot, 63, || Some(3.), 620., 120.).unwrap();
        assert_eq!(slot, Some(1));
        assert_eq!(total(&[0; WIDTH], 620., 120.), (0., 0));
    }

    #[test]
    fn birth_is_required_and_a_wrap_replaces_the_old_record() {
        let mut t = empty();
        retire(&mut t, 15, Some(12), Some(999), 7.).unwrap();
        assert!(!pending(t.data.as_flattened(), 12, 1000));
        assert!(pending(t.data.as_flattened(), 12, 999));
        retire(&mut t, 31, Some(1), Some(999), 8.).unwrap();
        assert!(!pending(t.data.as_flattened(), 12, 999));
        assert!(requested(
            t.data.as_flattened(),
            Some((12, Some(999), false, true))
        ));
        assert!(!requested(
            t.data.as_flattened(),
            Some((12, Some(999), true, true))
        ));
        assert!(pending(t.data.as_flattened(), 1, 999));
    }

    #[test]
    fn watch_consumes_once_and_takes_priority_over_retirement() {
        let mut t = empty();
        let mut seen = 0;
        ask(&mut t, || Some((1500.5, 500.))).unwrap();
        assert!(asked(t.data.as_flattened(), &mut seen, 600., 600., false).is_none());
        assert!(asked(t.data.as_flattened(), &mut seen, 2000., 600., false).is_none());
        ask(&mut t, || Some((1500.5, 501.))).unwrap();
        assert!(asked(t.data.as_flattened(), &mut seen, 1500.5, 600., true)
            .unwrap()
            .ends_with("1500 MB"));
        assert!(asked(t.data.as_flattened(), &mut seen, 1500.5, 600., true)
            .unwrap()
            .contains("replaced"));
    }
}
