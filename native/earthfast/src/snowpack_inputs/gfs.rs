//! NOAA GFS 0.25 degree, one forecast hour at a time.
use crate::snow::{self, MISSING, NF};
use crate::snowpack::{self, quantize, Z_MAX, Z_MIN};

#[cfg(feature = "snowpack-eccodes")]
use super::{record, Eccodes, InputSize, Method, Request, Transport};

const IDX_MAX: usize = 128 * 1024;
const MESSAGE_MAX: u64 = 16 * 1024 * 1024;
const OBJECT_MAX: u64 = 1024 * 1024 * 1024;
pub(super) const NI: usize = 1440;
pub(super) const NJ: usize = 721;
// J1's 36 replay hours plus six road look-ahead hours are published in the same cycle.
const MAX_LEAD: u8 = 41;

#[derive(Clone, Copy, PartialEq, Eq)]
#[repr(usize)]
enum Field {
    Land,
    Height,
    Air,
    Dew,
    U,
    V,
    Surface,
    Freezing,
    Depth,
    Humidity,
    Cloud,
    Precip,
    Sun,
}

const FIELD_COUNT: usize = Field::Sun as usize + 1;

#[derive(Clone, Copy)]
pub(super) struct Spec {
    pub name: &'static str,
    pub level: &'static str,
    /// Discipline, category, parameter number, first fixed surface type.
    pub grib: [i64; 4],
    pub height: i64,
    pub average: bool,
}

const SPECS: [Spec; FIELD_COUNT] = [
    spec("LAND", "surface", [2, 0, 0, 1], 0, false),
    spec("HGT", "surface", [0, 3, 5, 1], 0, false),
    spec("TMP", "2 m above ground", [0, 0, 0, 103], 2, false),
    spec("DPT", "2 m above ground", [0, 0, 6, 103], 2, false),
    spec("UGRD", "10 m above ground", [0, 2, 2, 103], 10, false),
    spec("VGRD", "10 m above ground", [0, 2, 3, 103], 10, false),
    spec("TMP", "surface", [0, 0, 0, 1], 0, false),
    spec("HGT", "0C isotherm", [0, 3, 5, 4], 0, false),
    spec("SNOD", "surface", [0, 1, 11, 1], 0, false),
    spec("RH", "2 m above ground", [0, 1, 1, 103], 2, false),
    spec("TCDC", "entire atmosphere", [0, 6, 1, 10], 0, false),
    spec("PRATE", "surface", [0, 1, 7, 1], 0, true),
    spec("DSWRF", "surface", [0, 4, 7, 1], 0, true),
];

const fn spec(
    name: &'static str,
    level: &'static str,
    grib: [i64; 4],
    height: i64,
    average: bool,
) -> Spec {
    Spec {
        name,
        level,
        grib,
        height,
        average,
    }
}

/// Byte range selected from the complete wgrib2 inventory. Offsets are inclusive.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GfsRange {
    pub parameter: &'static str,
    pub level: &'static str,
    pub first: u64,
    pub last: u64,
    /// The start of the source interval relative to the cycle (same as lead for snapshots).
    pub start_hour: u8,
    field: usize,
}

impl GfsRange {
    pub(super) fn spec(&self) -> Spec {
        SPECS[self.field]
    }
}

pub fn gfs_url(cycle: u32, lead: u8) -> Result<String, String> {
    let hour = cycle % 100;
    let day = cycle / 100;
    if snowpack::ymd_day(day).is_none() || !matches!(hour, 0 | 6 | 12 | 18) || lead > MAX_LEAD {
        return Err(format!("invalid GFS cycle {cycle} or lead {lead}"));
    }
    Ok(format!(
        "https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{day}/{hour:02}/atmos/gfs.t{hour:02}z.pgrb2.0p25.f{lead:03}"
    ))
}

pub fn gfs_ranges(
    cycle: u32,
    lead: u8,
    idx: &[u8],
    object_len: u64,
) -> Result<Vec<GfsRange>, String> {
    gfs_url(cycle, lead)?;
    if idx.is_empty() || idx.len() > IDX_MAX || !(1..=OBJECT_MAX).contains(&object_len) {
        return Err("GFS inventory or object length out of bounds".into());
    }
    let idx = std::str::from_utf8(idx).map_err(|_| "GFS inventory is not UTF-8")?;
    let stamp = format!("d={cycle}");
    let instant = if lead == 0 {
        "anl".into()
    } else {
        format!("{lead} hour fcst")
    };
    let average_end = format!("-{lead} hour ave fcst");
    let mut offsets = Vec::new();
    let mut selected = Vec::new();
    for (i, line) in idx.lines().enumerate() {
        let mut parts = line.split(':');
        let number = parts.next().and_then(|s| s.parse::<usize>().ok());
        let first = parts.next().and_then(|s| s.parse::<u64>().ok());
        let meta = (parts.next(), parts.next(), parts.next(), parts.next());
        let (Some(first), (Some(date), Some(parameter), Some(level), Some(time))) = (first, meta)
        else {
            return Err(format!("invalid GFS inventory line {}", i + 1));
        };
        if number != Some(i + 1)
            || date != stamp
            || first >= object_len
            || (i == 0 && first != 0)
            || offsets.last().is_some_and(|&last| first <= last)
        {
            return Err(format!(
                "invalid GFS cycle or offset on inventory line {}",
                i + 1
            ));
        }
        offsets.push(first);
        for (field, spec) in SPECS.iter().copied().enumerate() {
            if (parameter, level) != (spec.name, spec.level) {
                continue;
            }
            let start = if spec.average {
                time.strip_suffix(&average_end)
                    .and_then(|s| s.parse::<u8>().ok())
                    .filter(|&start| (1..=6).contains(&lead.saturating_sub(start)))
            } else {
                (time == instant).then_some(lead)
            };
            if let Some(start) = start {
                selected.push((field, start, i));
            }
        }
    }
    offsets.push(object_len);
    let mut picks = [None; FIELD_COUNT];
    for (field, start, i) in selected {
        match picks[field] {
            Some((best, _)) if best == start => {
                return Err(format!(
                    "duplicate GFS {} {}",
                    SPECS[field].name, SPECS[field].level
                ));
            }
            Some((best, _)) if best > start => {}
            _ => picks[field] = Some((start, i)),
        }
    }
    let mut ranges = Vec::new();
    for (field, spec) in SPECS.iter().enumerate() {
        if spec.average && lead == 0 {
            continue;
        }
        let (start_hour, i) = picks[field].ok_or_else(|| {
            format!(
                "f{lead:03} has no GFS {} {} of the expected interval",
                spec.name, spec.level
            )
        })?;
        if offsets[i + 1] - offsets[i] > MESSAGE_MAX {
            return Err(format!("GFS {} range exceeds byte cap", spec.name));
        }
        ranges.push(GfsRange {
            parameter: spec.name,
            level: spec.level,
            first: offsets[i],
            last: offsets[i + 1] - 1,
            start_hour,
            field,
        });
    }
    ranges.sort_unstable_by_key(|r| r.first);
    Ok(ranges)
}

pub(super) struct Plane {
    pub values: Vec<f64>,
    pub start: u8,
    /// The maximum absolute packing error at one grid point, in native units.
    pub error: f64,
}

/// One decoded lead hour, retained as the predecessor for the next hour's averages.
pub struct GfsHour {
    cycle: u32,
    lead: u8,
    planes: [Option<Plane>; FIELD_COUNT],
}

/// Land, orography and weather in the GFS 1440 x 721 point order.
pub struct GfsGrid {
    points: Vec<Option<Forcing>>,
}

/// One point or one 0.25 degree cell in snow.rs's field order and units.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Forcing {
    pub z_cell: i16,
    pub fields: [i32; NF],
}

fn pack_value(field: usize, value: f64) -> Result<i32, String> {
    let (lo, hi) = snowpack::F_RANGE[field];
    let scale = snowpack::F_SCALE[field];
    if !value.is_nan() && (value < f64::from(lo) / scale || value > f64::from(hi) / scale) {
        return Err(format!("GFS forcing field {field} out of range: {value}"));
    }
    quantize(field, value)
}

impl GfsHour {
    /// Call in lead order. A multi-hour average requires the preceding lead from this
    /// cycle with the same interval start. Analysis has no trailing interval.
    pub fn quantize(&self, previous: Option<&GfsHour>) -> Result<GfsGrid, String> {
        if let Some(p) = previous {
            if p.cycle != self.cycle || p.lead.checked_add(1) != Some(self.lead) {
                return Err("GFS predecessor is from a different cycle or lead".into());
            }
        }
        let interval = |field| {
            let Some(current) = self.plane(field) else {
                return Ok(None);
            };
            let hours = self.lead - current.start;
            let before = if hours == 1 {
                None
            } else {
                Some(
                    previous
                        .and_then(|p| p.plane(field))
                        .filter(|p| p.start == current.start)
                        .ok_or("GFS multi-hour average requires a matching previous interval")?,
                )
            };
            Ok::<_, String>(Some((current, before, hours)))
        };
        let precip = interval(Field::Precip)?;
        let sun = interval(Field::Sun)?;
        let values = |field| &self.plane(field).expect("required GFS plane").values;
        let mut points = Vec::with_capacity(NI * NJ);
        for (i, &land) in values(Field::Land).iter().enumerate() {
            if !(0.0..=1.0).contains(&land) {
                return Err(format!("invalid GFS land mask at point {i}"));
            }
            if land < 0.5 {
                points.push(None);
                continue;
            }
            let height = values(Field::Height)[i];
            if !(f64::from(Z_MIN)..=f64::from(Z_MAX)).contains(&height) {
                return Err(format!("GFS orography at point {i} outside snowpack range"));
            }
            let at = |field| values(field)[i];
            let u = at(Field::U);
            let v = at(Field::V);
            let actual = [
                (snow::F_T2M, at(Field::Air) - 273.15),
                (snow::F_TD, at(Field::Dew) - 273.15),
                (snow::F_WIND, (u * u + v * v).sqrt()),
                (snow::F_TSURF, at(Field::Surface) - 273.15),
                (snow::F_ZFREEZE, at(Field::Freezing)),
                (snow::F_DEPTH, at(Field::Depth) * 1000.0),
                (snow::F_RH, at(Field::Humidity)),
                (snow::F_CLOUD, at(Field::Cloud)),
                (snow::F_PRECIP, hourly_mean(precip, i)? * 3600.0),
                (snow::F_SW, hourly_mean(sun, i)?),
            ];
            let mut fields = [MISSING; NF];
            // TW and SNOWWE are absent: snow.rs estimates wet bulb and phases the precipitation.
            for (field, value) in actual {
                let missing = field == snow::F_ZFREEZE
                    || (self.lead == 0 && matches!(field, snow::F_PRECIP | snow::F_SW));
                if value.is_nan() && !missing {
                    return Err(format!("GFS forcing field {field} missing at point {i}"));
                }
                fields[field] = pack_value(field, value).map_err(|e| format!("point {i}: {e}"))?;
            }
            points.push(Some(Forcing {
                z_cell: height.round() as i16,
                fields,
            }));
        }
        Ok(GfsGrid { points })
    }

    fn plane(&self, field: Field) -> Option<&Plane> {
        self.planes[field as usize].as_ref()
    }
}

fn hourly_mean(interval: Option<(&Plane, Option<&Plane>, u8)>, i: usize) -> Result<f64, String> {
    let Some((current, before, hours)) = interval else {
        return Ok(f64::NAN);
    };
    let value = current.values[i];
    if !value.is_finite() || value < 0.0 {
        return Err(format!("invalid GFS average at point {i}"));
    }
    let Some(before) = before else {
        return Ok(value);
    };
    let previous = before.values[i];
    let now_weight = f64::from(hours);
    let before_weight = f64::from(hours - 1);
    let value_hour = value * now_weight - previous * before_weight;
    let error = current.error * now_weight + before.error * before_weight;
    if !previous.is_finite() || previous < 0.0 || value_hour < -error {
        return Err(format!("invalid GFS hourly difference at point {i}"));
    }
    // A cancellation smaller than the combined GRIB packing error can occur at dry/dark transitions.
    Ok(value_hour.max(0.0))
}

impl GfsGrid {
    /// Cell coordinates follow snowpack's NW origin at 90N, 180W. Average the
    /// already-quantized land corners in NW, NE, SW, SE order, rounding ties away
    /// from zero. Missing readings contribute no sample. A water-only cell is None.
    pub fn cell(
        &self,
        ci: u16,
        cj: u16,
        local_hour: u8,
        utc_month: u8,
    ) -> Result<Option<Forcing>, String> {
        let (ci, cj) = (usize::from(ci), usize::from(cj));
        if ci >= NI || cj >= NJ - 1 || local_hour > 23 || !(1..=12).contains(&utc_month) {
            return Err("invalid GFS cell or local calendar".into());
        }
        let west = (ci + NI / 2) % NI;
        let east = (west + 1) % NI;
        let corners = [(cj, west), (cj, east), (cj + 1, west), (cj + 1, east)];
        let mut sums = [0; NF];
        let mut counts = [0; NF];
        let (mut count, mut height) = (0, 0);
        for (row, col) in corners {
            if let Some(point) = self.points[row * NI + col] {
                count += 1;
                height += i32::from(point.z_cell);
                for (f, v) in point.fields.into_iter().enumerate() {
                    if v != MISSING {
                        sums[f] += v;
                        counts[f] += 1;
                    }
                }
            }
        }
        if count == 0 {
            return Ok(None);
        }
        let mut fields = [MISSING; NF];
        for f in 0..NF {
            if counts[f] != 0 {
                fields[f] = mean(sums[f], counts[f]);
            }
        }
        fields[snow::F_HOUR] = i32::from(local_hour);
        fields[snow::F_MONTH] = i32::from(utc_month);
        Ok(Some(Forcing {
            z_cell: mean(height, count) as i16,
            fields,
        }))
    }
}

fn mean(sum: i32, n: i32) -> i32 {
    (sum + sum.signum() * (n / 2)) / n
}

#[cfg(feature = "snowpack-eccodes")]
pub fn fetch_gfs_hour(
    cycle: u32,
    lead: u8,
    http: &mut impl Transport,
    decoder: &Eccodes,
    log: &mut impl FnMut(InputSize),
) -> Result<GfsHour, String> {
    fetch_hour(cycle, lead, http, log, |range, body| {
        decoder.decode(cycle, lead, range, body)
    })
}

#[cfg(feature = "snowpack-eccodes")]
fn fetch_hour(
    cycle: u32,
    lead: u8,
    http: &mut impl Transport,
    log: &mut impl FnMut(InputSize),
    mut decode: impl FnMut(&GfsRange, &[u8]) -> Result<Plane, String>,
) -> Result<GfsHour, String> {
    let url = gfs_url(cycle, lead)?;
    let head = Request {
        method: Method::Head,
        url: url.clone(),
        range: None,
        if_match: None,
        max_bytes: 0,
    }
    .send(http)?;
    if head.status != 200 {
        return Err(format!("{url}: HEAD status {}", head.status));
    }
    let object_len = head.content_length.ok_or("GFS HEAD has no object length")?;
    let etag = head
        .etag
        .filter(|s| {
            (3..=128).contains(&s.len())
                && s.starts_with('"')
                && s.ends_with('"')
                && s[1..s.len() - 1]
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() || b == b'-')
        })
        .ok_or("GFS HEAD has no strong S3 ETag")?;
    let idx_url = format!("{url}.idx");
    let idx = Request::get(idx_url.clone(), IDX_MAX).send(http)?;
    if idx.status != 200 {
        return Err(format!("{idx_url}: GET status {}", idx.status));
    }
    let ranges = gfs_ranges(cycle, lead, &idx.body, object_len)?;
    record(idx_url, &idx.body, log);
    let mut planes = std::array::from_fn(|_| None);
    for range in ranges {
        let size = (range.last - range.first + 1) as usize;
        let request = Request {
            method: Method::Get,
            url: url.clone(),
            range: Some((range.first, range.last)),
            if_match: Some(etag.clone()),
            max_bytes: size,
        };
        let res = request.send(http)?;
        if res.status != 206
            || res.content_range != Some((range.first, range.last, object_len))
            || res.body.len() != size
            || res.etag.as_deref() != Some(&etag)
        {
            return Err(format!(
                "{url}: unexpected response for {}-{}",
                range.first, range.last
            ));
        }
        let plane = decode(&range, &res.body)?;
        record(
            format!("{url}#bytes={}-{};etag={etag}", range.first, range.last),
            &res.body,
            log,
        );
        planes[range.field] = Some(plane);
    }
    Ok(GfsHour {
        cycle,
        lead,
        planes,
    })
}

#[cfg(test)]
#[path = "gfs/tests.rs"]
mod tests;
