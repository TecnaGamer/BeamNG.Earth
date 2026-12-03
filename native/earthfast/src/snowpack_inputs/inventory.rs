//! Shared single-message wgrib2 inventory and inclusive range planning.

pub(super) const IDX_MAX: usize = 128 * 1024;
const MESSAGE_MAX: u64 = 16 * 1024 * 1024;
const OBJECT_MAX: u64 = 1024 * 1024 * 1024;

struct Record<'a> {
    first: u64,
    parameter: &'a str,
    level: &'a str,
    time: &'a str,
}

pub(crate) struct Inventory<'a> {
    source: &'static str,
    records: Vec<Record<'a>>,
    object_len: u64,
}

pub(crate) struct Range {
    pub first: u64,
    pub last: u64,
    pub start_hour: u16,
}

impl<'a> Inventory<'a> {
    pub(crate) fn parse(
        source: &'static str,
        cycle: u32,
        idx: &'a [u8],
        object_len: u64,
    ) -> Result<Self, String> {
        if idx.is_empty() || idx.len() > IDX_MAX || !(1..=OBJECT_MAX).contains(&object_len) {
            return Err(format!("{source} inventory or object length out of bounds"));
        }
        let idx =
            std::str::from_utf8(idx).map_err(|_| format!("{source} inventory is not UTF-8"))?;
        let stamp = format!("d={cycle}");
        let mut records: Vec<Record<'_>> = Vec::new();
        for (i, line) in idx.lines().enumerate() {
            let mut parts = line.split(':');
            let number = parts.next().and_then(|s| s.parse::<usize>().ok());
            let first = parts.next().and_then(|s| s.parse::<u64>().ok());
            let meta = (parts.next(), parts.next(), parts.next(), parts.next());
            let (Some(first), (Some(date), Some(parameter), Some(level), Some(time))) =
                (first, meta)
            else {
                return Err(format!("invalid {source} inventory line {}", i + 1));
            };
            if number != Some(i + 1)
                || date != stamp
                || first >= object_len
                || (i == 0 && first != 0)
                || records.last().is_some_and(|last| first <= last.first)
            {
                return Err(format!(
                    "invalid {source} cycle or offset on inventory line {}",
                    i + 1
                ));
            }
            records.push(Record {
                first,
                parameter,
                level,
                time,
            });
        }
        Ok(Self {
            source,
            records,
            object_len,
        })
    }

    /// Choose the latest start for a matching record at the requested valid hour.
    pub(crate) fn select(
        &self,
        parameter: &str,
        level: &str,
        start_hour: impl Fn(&str) -> Option<u16>,
    ) -> Result<Option<Range>, String> {
        let mut pick = None;
        for (i, record) in self.records.iter().enumerate() {
            if (record.parameter, record.level) != (parameter, level) {
                continue;
            }
            let Some(start) = start_hour(record.time) else {
                continue;
            };
            match pick {
                Some((best, _)) if best == start => {
                    return Err(format!("duplicate {} {parameter} {level}", self.source));
                }
                Some((best, _)) if best > start => {}
                _ => pick = Some((start, i)),
            }
        }
        let Some((start_hour, i)) = pick else {
            return Ok(None);
        };
        let first = self.records[i].first;
        let end = self.records.get(i + 1).map_or(self.object_len, |r| r.first);
        if end - first > MESSAGE_MAX {
            return Err(format!(
                "{} {parameter} range exceeds byte cap",
                self.source
            ));
        }
        Ok(Some(Range {
            first,
            last: end - 1,
            start_hour,
        }))
    }
}
