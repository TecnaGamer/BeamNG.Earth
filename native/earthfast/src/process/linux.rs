//! Numeric fields used by the Linux memory probes. No cached readings.
//! A process can exit between selecting its PID and opening the file.
#[derive(Debug, PartialEq)]
pub enum Error {
    NoField,
    Invalid,
}

fn integer(field: Option<&str>) -> Result<i128, Error> {
    field
        .ok_or(Error::NoField)?
        .parse()
        .map_err(|_| Error::Invalid)
}

#[derive(Default, Debug, PartialEq)]
pub struct Kb {
    pub resident: i128,
    pub swapped: i128,
}

impl Kb {
    pub fn parts(&self) -> (f64, f64) {
        (self.resident as f64 / 1024., self.swapped as f64 / 1024.)
    }
    pub fn total(&self) -> Option<f64> {
        Some(self.resident.checked_add(self.swapped)? as f64 / 1024.)
    }
}

pub fn status(text: &str, private: bool) -> Result<Kb, Error> {
    let key = if private { "RssAnon:" } else { "VmRSS:" };
    let mut out = Kb::default();
    for line in text.lines() {
        if line.starts_with(key) {
            out.resident = integer(line.split_ascii_whitespace().nth(1))?;
        } else if line.starts_with("VmSwap:") {
            out.swapped = integer(line.split_ascii_whitespace().nth(1))?;
        }
    }
    Ok(out)
}

pub fn statm(text: &str, page_size: impl FnOnce() -> Option<u64>) -> Result<f64, Error> {
    let pages = integer(text.split_ascii_whitespace().nth(1))?;
    let page_bytes = page_size().ok_or(Error::Invalid)?;
    Ok(pages.checked_mul(page_bytes.into()).ok_or(Error::Invalid)? as f64 / 1048576.)
}

pub fn birth(stat: &[u8]) -> Option<u64> {
    // A name may contain spaces, parentheses, or bytes outside UTF-8.
    // The first field after the final parenthesis is field 3 (state).
    let end = stat.iter().rposition(|&b| b == b')')?;
    let ticks = stat[end + 1..]
        .split(u8::is_ascii_whitespace)
        .filter(|s| !s.is_empty())
        .nth(19)?;
    std::str::from_utf8(ticks).ok()?.parse().ok()
}

pub enum Proportional {
    // The watchdog applies its swap weight to the two latest fields.
    Watchdog,
    // The performance log adds every Pss and SwapPss line, including repeats.
    Report,
}
pub fn proportional(text: &str, mode: Proportional) -> Option<Kb> {
    let mut out = Kb::default();
    for line in text.lines() {
        let field = if line.starts_with("Pss:") {
            &mut out.resident
        } else if line.starts_with("SwapPss:") {
            &mut out.swapped
        } else {
            continue;
        };
        let n = integer(line.split_ascii_whitespace().nth(1)).ok()?;
        *field = match mode {
            Proportional::Report => field.checked_add(n)?,
            Proportional::Watchdog => n,
        };
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn own_and_private_are_different() {
        let sample = "VmRSS: 4096 kB\nRssAnon: 128 kB\nVmSwap: 512 kB\n";
        assert_eq!(status(sample, false).unwrap().total(), Some(4.5));
        assert_eq!(status(sample, true).unwrap().parts(), (0.125, 0.5));
        assert_eq!(status("VmRSS:", false), Err(Error::NoField));
    }
    #[test]
    fn repeated_lines_and_partitions() {
        let sample = "Pss: 256 kB\nPss_File: 256 kB\nPss: 512 kB\nSwapPss: 256 kB\n";
        assert_eq!(
            proportional(sample, Proportional::Watchdog)
                .unwrap()
                .parts(),
            (0.5, 0.25)
        );
        assert_eq!(
            proportional(sample, Proportional::Report).unwrap().total(),
            Some(1.0)
        );
        assert_eq!(statm("100 8 0", || Some(65536)), Ok(0.5));
    }
    #[test]
    fn field_22_is_independent_of_the_process_name_and_state() {
        let mut stat = b"21 (x) \xff) Z ".to_vec();
        stat.extend(b"0 ".repeat(18));
        stat.extend(b"5778899900 0 1");
        assert_eq!(birth(&stat), Some(5778899900));
        assert_eq!(birth(b"21 (abc) Z 0"), None);
    }
}
