//! A frozen cell-centre zone raster and offsets generated with pinned TZif data.
use super::{pinned, Sources};
use crate::snowpack;
use std::path::Path;

const CELLS: usize = snowpack::CELLS_X as usize * snowpack::CELLS_Y as usize;
type Periods = Vec<(u32, i32)>;

pub struct Clock {
    zones: Vec<u16>,
    offsets: Vec<Periods>,
}

impl Clock {
    pub fn open(
        path: &Path,
        sha: &str,
        start: u32,
        end: u32,
        sources: &mut Sources,
    ) -> Result<Self, String> {
        let data = pinned(path, 1 << 20, sha)?;
        let table: serde_json::Value = serde_json::from_slice(&data).map_err(|e| e.to_string())?;
        let first = hour(&table["first"])?;
        let last = hour(&table["last"])?;
        let tzdata = table["tzif_sha256"].as_str().and_then(snowpack::unhex32);
        if table["format"] != "BSTZ-v1"
            || table["tzdata"].as_str().filter(|s| !s.is_empty()).is_none()
            || tzdata.is_none()
            || first > start
            || last < end
        {
            return Err("wrong timezone table, tzdata pin or coverage".into());
        }
        let sha_raster = table["raster_sha256"]
            .as_str()
            .ok_or("missing timezone raster digest")?;
        let grid = pinned(&path.with_extension("u16"), CELLS * 2, sha_raster)?;
        if grid.len() != CELLS * 2 {
            return Err("timezone raster must contain 1440 x 720 u16 values".into());
        }
        let zones = grid
            .chunks_exact(2)
            .map(|b| u16::from_le_bytes([b[0], b[1]]))
            .collect::<Vec<_>>();
        let list = table["zones"]
            .as_array()
            .ok_or("missing timezone transitions")?;
        let mut offsets = Vec::with_capacity(list.len());
        let mut previous = None;
        for zone in list {
            let entries = zone
                .as_array()
                .filter(|v| v.len() == 2)
                .ok_or("bad timezone entry")?;
            let name = entries[0].as_str().ok_or("missing zone name")?;
            if name.is_empty() || previous >= Some(name) {
                return Err("unsorted or duplicate timezone names".into());
            }
            previous = Some(name);
            let periods: Periods =
                serde_json::from_value(entries[1].clone()).map_err(|e| e.to_string())?;
            if periods.first().map(|p| p.0) != Some(first)
                || periods.last().is_some_and(|p| p.0 > last)
                || periods.windows(2).any(|w| w[0].0 >= w[1].0)
                || periods.iter().any(|p| !(-86400..=86400).contains(&p.1))
            {
                return Err(format!("invalid timezone transitions for {name}"));
            }
            offsets.push(periods);
        }
        if zones.iter().any(|&z| usize::from(z) >= offsets.len()) {
            return Err("timezone raster refers to an unknown zone".into());
        }
        sources.add("tz_table", snowpack::sha256(&data))?;
        sources.add("tz_centres", snowpack::sha256(&grid))?;
        sources.add("tzdata_tzif", tzdata.unwrap())?;
        Ok(Self { zones, offsets })
    }

    pub fn zone(&self, ci: u16, cj: u16) -> usize {
        self.zones[usize::from(cj) * usize::from(snowpack::CELLS_X) + usize::from(ci)].into()
    }

    /// One calculation per zone per valid hour, with second offsets for fractional zones.
    pub fn at(&self, valid: u32) -> Vec<(u8, u8)> {
        self.offsets.iter().map(|p| local(p, valid)).collect()
    }
}

fn hour(v: &serde_json::Value) -> Result<u32, String> {
    v.as_u64()
        .and_then(|h| u32::try_from(h).ok())
        .ok_or_else(|| "missing timezone UTC hour".into())
}

fn local(periods: &Periods, utc: u32) -> (u8, u8) {
    let offset = periods[periods.partition_point(|p| p.0 <= utc) - 1].1;
    let hours = (i64::from(utc) * 3600 + i64::from(offset)).div_euclid(3600) as u32;
    (
        hours.rem_euclid(24) as u8,
        snowpack::h0_text(hours)[4..6].parse().unwrap(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn j2c_local_calendar() {
        let jan = snowpack::h0_parse("2027010100").unwrap();
        assert_eq!(local(&vec![(jan - 24, -18000)], jan), (19, 12));
        assert_eq!(local(&vec![(jan - 24, 19800)], jan), (5, 1));
        let spring = snowpack::h0_parse("2027031407").unwrap();
        let periods = vec![(jan - 24, -18000), (spring, -14400)];
        assert_eq!(local(&periods, spring - 1), (1, 3));
        assert_eq!(local(&periods, spring), (3, 3));
        let fall = snowpack::h0_parse("2027110706").unwrap();
        let periods = vec![(jan - 24, -14400), (fall, -18000)];
        assert_eq!(local(&periods, fall - 1), (1, 11));
        assert_eq!(local(&periods, fall), (1, 11));
    }
}
