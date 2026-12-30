//! Open-Meteo background admission. One lock spans the HTTP attempt, never a
//! retry sleep. The journal contains only counters, timing and breaker state.
//! Legacy netstats are observed read-only, including attempts by other clients
//! once those clients flush their statistics.
use std::{
    fs::{self, File},
    io::{self, Read, Write},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const SOFT: u64 = 1000;
const HARD: u64 = 1500;
const BACKGROUND: u64 = SOFT * 8 / 10;
const BURST: f64 = 4.;
const RESERVE: f64 = 0.75 * BURST;
const RATE: f64 = 0.25;
const WINDOW: f64 = 30.;
const OPEN: f64 = 30.;
const MAX_OPEN: f64 = 900.;
const DAY: u64 = 86400;
const JOURNAL: &str = "open-meteo-v1.json";

fn wall() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

// Gregorian civil dates, same March-based arithmetic as snowpack.rs.
fn date(day: u64) -> (i64, i64, i64) {
    let z = day as i64 + 719_468;
    let era = z / 146_097;
    let doe = z % 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (
        yoe + era * 400 + i64::from(m <= 2),
        m,
        doy - (153 * mp + 2) / 5 + 1,
    )
}

// HTTP-date including the two obsolete wire forms. Only UTC is supported.
fn http_time(value: &str, now: f64) -> Option<f64> {
    let mut fields = value.split_ascii_whitespace();
    fields.next()?; // weekday
    let first = fields.next()?;
    let (d, m, y, time) = if first.contains('-') {
        let mut parts = first.split('-');
        let result = (parts.next()?, parts.next()?, parts.next()?, fields.next()?);
        if parts.next().is_some() || !fields.next()?.eq_ignore_ascii_case("GMT") {
            return None;
        }
        result
    } else if first.as_bytes().first()?.is_ascii_alphabetic() {
        let day = fields.next()?;
        let time = fields.next()?;
        (day, first, fields.next()?, time)
    } else {
        let result = (first, fields.next()?, fields.next()?, fields.next()?);
        if !fields.next()?.eq_ignore_ascii_case("GMT") {
            return None;
        }
        result
    };
    if fields.next().is_some() {
        return None;
    }
    let mut year = y.parse::<i64>().ok()?;
    if y.len() == 2 {
        let current = date(now as u64 / DAY).0;
        year += current / 100 * 100;
        if year > current + 50 {
            year -= 100;
        }
    }
    if !(1601..=9999).contains(&year) {
        return None;
    }
    let month = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ]
    .iter()
    .position(|s| m.eq_ignore_ascii_case(s))? as i64
        + 1;
    let day = d.parse::<u32>().ok()?;
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = [
        31,
        28 + u32::from(leap),
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    if day == 0 || day > days[month as usize - 1] {
        return None;
    }
    let mut clock = time.split(':');
    let h = clock.next()?.parse::<u32>().ok()?;
    let min = clock.next()?.parse::<u32>().ok()?;
    let sec = clock.next()?.parse::<u32>().ok()?;
    if h > 23 || min > 59 || sec > 59 || clock.next().is_some() {
        return None;
    }
    let y0 = year - 1;
    let days = 365 * y0 + y0 / 4 - y0 / 100 + y0 / 400 - 719162
        + i64::from(days[..month as usize - 1].iter().sum::<u32>())
        + i64::from(day)
        - 1;
    Some((days * 86400 + i64::from(h * 3600 + min * 60 + sec)) as f64)
}

fn retry_after(value: &str, now: f64) -> Option<f64> {
    if value.len() > 128 {
        return None;
    }
    let value = value.trim();
    let seconds = match value.parse::<f64>() {
        Ok(delta) => delta,
        Err(_) => http_time(value, now)? - now,
    };
    (!seconds.is_nan()).then(|| seconds.clamp(1., MAX_OPEN))
}

struct State {
    day: u64,
    native: u64,
    legacy: u64,
    tokens: f64,
    at: f64,
    open_until: Option<f64>,
    backoff: f64,
    failures: Vec<f64>,
}

impl State {
    fn new(now: f64) -> Self {
        Self {
            day: now as u64 / DAY,
            native: 0,
            legacy: 0,
            tokens: BURST,
            at: now,
            open_until: None,
            backoff: OPEN,
            failures: Vec::new(),
        }
    }

    fn take(&mut self, now: f64, legacy: u64) -> Result<(), f64> {
        let day = now as u64 / DAY;
        if day < self.day {
            return Err(120.);
        }
        if day != self.day {
            self.day = day;
            self.native = 0;
            self.legacy = 0;
        }
        self.legacy = self.legacy.max(legacy);
        let used = self.native.saturating_add(self.legacy);
        if used >= HARD.min(BACKGROUND) {
            return Err((DAY as f64 - now % DAY as f64).max(1.));
        }
        if let Some(until) = self.open_until {
            if now < until {
                return Err(until - now);
            }
        }
        if now > self.at {
            self.tokens = (self.tokens + RATE * (now - self.at)).min(BURST);
            self.at = now;
        }
        // try_take uses a strict comparison with the background reserve.
        if self.tokens <= RESERVE {
            return Err(((RESERVE - self.tokens) / RATE).max(0.001));
        }
        self.native += 1;
        self.tokens -= 1.;
        Ok(())
    }

    fn success(&mut self) {
        self.backoff = OPEN;
        self.open_until = None;
        self.failures.clear();
    }

    fn failure(&mut self, now: f64, status: Option<u16>, retry: Option<&str>) -> f64 {
        // These responses prove the host is reachable, even on a cache miss.
        if matches!(status, Some(200..=299 | 304 | 404 | 410)) {
            self.success();
            return 0.;
        }
        let pause = if matches!(status, Some(429 | 503)) {
            retry.and_then(|s| retry_after(s, now))
        } else {
            None
        };
        let wait = if let Some(wait) = pause {
            self.tokens = 0.;
            self.at = now + wait;
            wait
        } else if self.open_until.is_some() {
            self.backoff = (2. * self.backoff).min(MAX_OPEN);
            self.backoff
        } else {
            self.failures.retain(|t| now - *t <= WINDOW);
            if self.failures.len() < 4 {
                self.failures.push(now);
                return 0.;
            }
            self.backoff
        };
        self.failures.clear();
        self.open_until = Some(now + wait);
        wait
    }
}
fn read(path: &Path, limit: u64) -> io::Result<Option<Vec<u8>>> {
    let meta = match path.symlink_metadata() {
        Ok(meta) => meta,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    if !meta.is_file() || meta.len() > limit {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut data = Vec::new();
    File::open(path)?.take(limit + 1).read_to_end(&mut data)?;
    if data.len() as u64 > limit {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(Some(data))
}

fn legacy(dir: &Path, now: f64) -> io::Result<u64> {
    let (y, m, d) = date(now as u64 / DAY);
    let path = dir
        .join("netstats")
        .join(format!("{y:04}-{m:02}-{d:02}.json"));
    let Some(data) = read(&path, 2 * 1024 * 1024)? else {
        return Ok(0);
    };
    let stats: serde_json::Value = serde_json::from_slice(&data)?;
    let hosts = stats
        .get("hosts")
        .and_then(|h| h.as_object())
        .ok_or(io::ErrorKind::InvalidData)?;
    let Some(record) = hosts.get("api.open-meteo.com") else {
        return Ok(0);
    };
    record
        .get("requests")
        .and_then(|n| n.as_u64())
        .ok_or_else(|| io::ErrorKind::InvalidData.into())
}

impl State {
    fn load(dir: &Path, now: f64) -> io::Result<Self> {
        let Some(bytes) = read(&dir.join(JOURNAL), 1024)? else {
            return Ok(Self::new(now));
        };
        let (day, native, legacy, tokens, at, open_until, backoff, failures) =
            serde_json::from_slice(&bytes)?;
        let state = Self {
            day,
            native,
            legacy,
            tokens,
            at,
            open_until,
            backoff,
            failures,
        };
        if !(0.0..=BURST).contains(&state.tokens)
            || state.native > BACKGROUND
            || !(OPEN..=MAX_OPEN).contains(&state.backoff)
            || state.failures.len() > 4
        {
            return Err(io::ErrorKind::InvalidData.into());
        }
        Ok(state)
    }
    fn save(&self, dir: &Path) -> io::Result<()> {
        let data = serde_json::to_vec(&(
            self.day,
            self.native,
            self.legacy,
            self.tokens,
            self.at,
            self.open_until,
            self.backoff,
            &self.failures,
        ))?;
        let tmp = dir.join("open-meteo-v1.tmp");
        // Only a previous interrupted write can leave this name while the
        // dedicated lock is held. Never follow a symlink or write in place.
        if tmp.symlink_metadata().is_ok_and(|m| m.is_file()) {
            fs::remove_file(&tmp)?;
        }
        let mut options = File::options();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut file = options.open(&tmp)?;
        let result = (|| {
            file.write_all(&data)?;
            file.sync_data()?;
            drop(file);
            fs::rename(&tmp, dir.join(JOURNAL))
        })();
        if result.is_err() {
            let _ = fs::remove_file(tmp);
        }
        result
    }
}

/// Released by name. Closing the file is not enough: a process that another
/// thread is starting right now holds a copy of the open file until its exec.
struct Lock(File);
impl Drop for Lock {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

pub struct Rate {
    cache: PathBuf,
    active: Option<(Lock, State)>,
    broken: bool,
}

impl Rate {
    pub fn new(cache: &Path) -> io::Result<Self> {
        fs::create_dir_all(cache)?;
        Ok(Self {
            cache: cache.to_owned(),
            active: None,
            broken: false,
        })
    }
    pub fn before(&mut self) -> Result<(), f64> {
        self.before_at(wall())
    }
    fn before_at(&mut self, now: f64) -> Result<(), f64> {
        if self.broken || self.active.is_some() {
            return Err(120.);
        }
        let lock = File::options()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(self.cache.join("open-meteo-v1.lock"))
            .map_err(|_| 120.)?;
        lock.try_lock().map_err(|_| 1.)?;
        let lock = Lock(lock);
        let mut state = State::load(&self.cache, now).map_err(|_| 120.)?;
        let previous = legacy(&self.cache, now).map_err(|_| 120.)?;
        state.take(now, previous)?;
        // Debit before I/O, including failed attempts and process termination.
        state.save(&self.cache).map_err(|_| 120.)?;
        self.active = Some((lock, state));
        Ok(())
    }
    fn finish(&mut self, update: impl FnOnce(&mut State) -> f64) -> f64 {
        let Some((_lock, mut state)) = self.active.take() else {
            return 120.;
        };
        let wait = update(&mut state);
        if state.save(&self.cache).is_err() {
            self.broken = true;
            return wait.max(120.);
        }
        wait
    }
    pub fn success(&mut self) {
        self.finish(|state| {
            state.success();
            0.
        });
    }
    pub fn failure(&mut self, status: Option<u16>, retry: Option<&str>) -> f64 {
        self.finish(|state| state.failure(wall(), status, retry))
    }
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strict_background_reserve_and_midnight() {
        let mut state = State::new(0.);
        assert!(state.take(0., 0).is_ok());
        assert!(state.take(0., 0).is_err()); // exactly 75% left
        assert!(state.take(0.5, 0).is_ok());
        assert!(state.take(4., 0).is_err());
        assert!(state.take(4.01, 0).is_ok());
        assert!(state.take(120., 796).is_ok());
        assert_eq!(state.take(160., 0), Err(86240.));
        assert!(state.take(86400., 0).is_ok());
        assert_eq!((state.native, state.legacy), (1, 0));
        assert!(state.take(86405., 1500).is_err());
    }

    #[test]
    fn five_failures_and_single_probe() {
        let mut s = State::new(0.);
        for at in [0., 10., 20., 30.] {
            assert_eq!(s.failure(at, None, None), 0.);
        }
        assert_eq!(s.failure(40., Some(500), None), 0.); // oldest expired
        assert_eq!(s.failure(40., Some(429), None), 30.);
        assert_eq!(s.take(69., 0), Err(1.));
        let mut time = 70.;
        for expected in [60., 120., 240., 480., 900., 900.] {
            s.take(time, 0).unwrap();
            assert_eq!(s.failure(time, Some(502), None), expected);
            time += expected;
        }
        s.take(time, 0).unwrap();
        s.failure(time, Some(404), None);
        assert_eq!(s.backoff, 30.);
        assert_eq!(s.open_until, None);
    }

    #[test]
    fn pause_empties_bucket_then_refills() {
        let mut s = State::new(0.);
        s.take(0., 0).unwrap();
        assert_eq!(s.failure(0., Some(503), Some("75")), 75.);
        assert_eq!(s.take(70., 0), Err(5.));
        assert!(s.take(75., 0).is_err());
        assert!(s.take(87., 0).is_err());
        s.take(87.1, 0).unwrap();
        s.success();
        assert_eq!(s.failure(90., Some(500), Some("80")), 0.);
    }

    #[test]
    fn retry_header() {
        for (input, expected) in [
            ("0", Some(1.)),
            (" -4 ", Some(1.)),
            ("25.25", Some(25.25)),
            ("987654", Some(900.)),
            ("NaN", None),
            ("bad", None),
            ("Mon, 29 Feb 2021 10:00:00 GMT", None),
        ] {
            assert_eq!(retry_after(input, 0.), expected);
        }
        for value in [
            "Sun, 06 Nov 1994 08:49:37 GMT",
            "Sunday, 06-Nov-94 08:49:37 GMT",
            "Sun Nov  6 08:49:37 1994",
        ] {
            assert_eq!(retry_after(value, 784111700.), Some(77.));
        }
        assert_eq!(date(0), (1970, 1, 1));
        assert_eq!(date(19782), (2024, 2, 29));
    }

    #[test]
    fn a_copy_of_the_open_lock_file_does_not_keep_the_lock() {
        let dir = std::env::temp_dir().join(format!(
            "weather-lock-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let mut first = Rate::new(&dir).unwrap();
        let mut second = Rate::new(&dir).unwrap();
        first.before_at(10.).unwrap();
        // The same open file, as a child process has it until its exec.
        let copy = first.active.as_ref().unwrap().0 .0.try_clone().unwrap();
        assert_eq!(second.before_at(20.), Err(1.));
        first.success();
        second.before_at(20.).unwrap();
        drop((copy, first, second));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn same_cache_cannot_spend_twice_or_modify_legacy() {
        let dir = std::env::temp_dir().join(format!(
            "weather-rate-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&dir).unwrap();
        fs::create_dir(dir.join("netstats")).unwrap();
        let path = dir.join("netstats/1970-01-01.json");
        let data = br#"{"hosts":{"api.open-meteo.com":{"requests":798}}}"#;
        fs::write(&path, data).unwrap();
        let mut first = Rate::new(&dir).unwrap();
        let mut second = Rate::new(&dir).unwrap();
        first.before_at(10.).unwrap();
        assert!(first.before_at(20.).is_err());
        assert!(second.before_at(20.).is_err());
        drop(first);
        second.before_at(20.).unwrap();
        second.failure(Some(404), None);
        assert!(second.before_at(30.).is_err());
        assert_eq!(fs::read(&path).unwrap(), data);
        assert_eq!(State::load(&dir, 30.).unwrap().native, 2);
        second.before_at(86405.).unwrap();
        second.success();
        fs::write(dir.join(JOURNAL), b"damaged").unwrap();
        assert!(second.before().is_err());
        fs::remove_dir_all(dir).unwrap();
    }
}
