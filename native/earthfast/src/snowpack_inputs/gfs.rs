//! NOAA GFS 0.25 degree. Each record at valid hour V combines snapshots at V
//! with mean PRATE and DSWRF over (V-1,V].
use crate::snow::{self, MISSING, NF};
use crate::snowpack::{self, quantize, Z_MAX, Z_MIN};

#[cfg(feature = "snowpack-eccodes")]
use super::{record, Eccodes, InputSize, Method, Request, Transport};

const IDX_MAX: usize = 128 * 1024;
const MESSAGE_MAX: u64 = 16 * 1024 * 1024;
const OBJECT_MAX: u64 = 1024 * 1024 * 1024;
pub(super) const NI: usize = 1440;
pub(super) const NJ: usize = 721;
const POINTS: usize = NI * NJ;
const UNIQUE_POINTS: usize = NI * (NJ - 2) + 2;
const CELLS: usize = NI * (NJ - 1);
const CYCLE_HOURS: u32 = 6;
const MAX_CATCH_UP: u32 = 240;
// H0 comes from the previous cycle. The replay and look-ahead end at H0+41.
const MAX_LEAD: u8 = 41;
/// Maximum budgeted failures per 1,000 of the global point or cell total.
/// Allow isolated bad values while refusing hours with widespread missing forcing.
pub const MAX_BAD_PERMILLE: usize = 1;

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

#[cfg(feature = "snowpack-eccodes")]
impl Spec {
    pub fn uses_packing_error(self) -> bool {
        self.average || matches!(self.name, "LAND" | "RH" | "TCDC")
    }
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

/// Select (cycle YYYYMMDDHH UTC, lead) for V, given the build cycle H0.
/// H0 and V are UTC hours since the Unix epoch, as in snowpack::h0_parse.
pub fn gfs_source_hour(h0: u32, valid: u32) -> Result<(u32, u8), String> {
    if h0 % CYCLE_HOURS != 0
        || valid < h0.saturating_sub(MAX_CATCH_UP)
        || valid.saturating_sub(h0) > u32::from(MAX_LEAD)
    {
        return Err("invalid GFS build cycle or valid hour".into());
    }
    let forecast_cycle = if valid > h0 {
        h0
    } else {
        // At a cycle boundary, use f006 of the cycle that ended there.
        (valid.checked_sub(1).ok_or("invalid GFS valid hour")? / CYCLE_HOURS) * CYCLE_HOURS
    };
    let cycle = snowpack::h0_text(forecast_cycle)
        .parse()
        .map_err(|_| "invalid GFS source cycle date")?;
    let lead = (valid - forecast_cycle) as u8;
    validate_cycle_lead(cycle, lead)?;
    if snowpack::h0_parse(&snowpack::h0_text(h0)) != Some(h0) {
        return Err("invalid GFS build cycle date".into());
    }
    Ok((cycle, lead))
}

fn validate_cycle_lead(cycle: u32, lead: u8) -> Result<(), String> {
    let hour = cycle % 100;
    let day = cycle / 100;
    if snowpack::ymd_day(day).is_none()
        || !matches!(hour, 0 | 6 | 12 | 18)
        || !(1..=MAX_LEAD).contains(&lead)
    {
        return Err(format!("invalid GFS cycle {cycle} or lead {lead}"));
    }
    Ok(())
}

pub fn gfs_url(cycle: u32, lead: u8) -> Result<String, String> {
    validate_cycle_lead(cycle, lead)?;
    let hour = cycle % 100;
    let day = cycle / 100;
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
    let instant = format!("{lead} hour fcst");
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
    points: Vec<Point>,
    failures: GfsFailureCounts,
}

#[derive(Clone, Copy)]
struct Point {
    /// None means the land mask itself was invalid.
    land: Option<bool>,
    forcing: Option<Forcing>,
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Failure {
    Sea,
    // A corrupt mask or land point takes precedence when collapsing a pole row.
    LandOrUnknown,
}

impl Point {
    fn failure(&self) -> Option<Failure> {
        match (self.land, self.forcing.as_ref()) {
            (Some(false), None) => Some(Failure::Sea),
            (Some(true), None) | (None, _) => Some(Failure::LandOrUnknown),
            (Some(_), Some(_)) => None,
        }
    }
}

#[derive(Default)]
struct FailureTally {
    land_or_unknown: usize,
    sea: usize,
}

impl FailureTally {
    fn add(&mut self, failure: Option<Failure>) {
        match failure {
            Some(Failure::LandOrUnknown) => self.land_or_unknown += 1,
            Some(Failure::Sea) => self.sea += 1,
            None => {}
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct GfsFailureCounts {
    /// Budgeted point failures, with each pole counted once.
    pub bad_points: usize,
    /// Budgeted cell failures, with cells failing solely at a pole counted once per pole.
    pub bad_cells: usize,
    /// Known sea point failures, with each pole counted once.
    pub bad_sea_points: usize,
    /// All-sea cell failures, with cells failing solely at a pole counted once per pole.
    pub bad_sea_cells: usize,
    /// Not a failure and outside every budget: sea points whose bitmap-missing SNOD was
    /// read as 0 mm (see `sea_snow_depth`), with each pole counted once.
    pub sea_snod_zero_points: usize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GfsCell {
    pub forcing: Forcing,
    /// True when all four corners are sea points.
    pub is_sea: bool,
}

/// One point or one 0.25 degree cell in snow.rs's field order and units.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Forcing {
    pub z_cell: i16,
    pub fields: [i32; NF],
}

/// GFS SNOD carries a bitmap that omits open water (2026-12-01 f001-f006: 552,105 points, all
/// with LAND < 0.5 and none on land). Snow depth over water without land is physically zero, so a
/// bitmap-missing SNOD at a sea point (the same LAND < 0.5 rule as `GfsCell::is_sea`) reads as
/// 0 m. Sea ice points carry a decoded depth. A missing SNOD at a land point stays a failure.
/// No other forcing field is bitmapped over sea in those leads, so no other field is filled.
fn sea_snow_depth(land: bool, depth: f64) -> f64 {
    if depth.is_nan() && !land {
        0.0
    } else {
        depth
    }
}

/// Count the points matching `hit`, with each pole row counted at most once.
fn count_once_per_pole(hit: impl Fn(usize) -> bool) -> usize {
    let interior = (NI..POINTS - NI).filter(|&i| hit(i)).count();
    let poles = [0, POINTS - NI]
        .into_iter()
        .filter(|&row| (row..row + NI).any(&hit))
        .count();
    interior + poles
}

fn clamp_packed(value: f64, lo: f64, hi: f64, error: f64) -> Option<f64> {
    (lo - error..=hi + error)
        .contains(&value)
        .then(|| value.clamp(lo, hi))
}

fn pack_value(field: usize, value: f64, error: f64) -> Option<i32> {
    if value.is_nan() {
        return (field == snow::F_ZFREEZE).then_some(MISSING);
    }
    let (lo, hi) = snowpack::F_RANGE[field];
    let scale = snowpack::F_SCALE[field];
    quantize(
        field,
        clamp_packed(value, f64::from(lo) / scale, f64::from(hi) / scale, error)?,
    )
    .ok()
}

impl GfsHour {
    /// Call in lead order. A multi-hour average requires the preceding lead from this
    /// cycle with the same interval start. Accepted grids expose their failure counts.
    pub fn quantize(&self, previous: Option<&GfsHour>) -> Result<GfsGrid, String> {
        validate_cycle_lead(self.cycle, self.lead)?;
        if let Some(p) = previous {
            if p.cycle != self.cycle || p.lead.checked_add(1) != Some(self.lead) {
                return Err("GFS predecessor is from a different cycle or lead".into());
            }
        }
        let interval = |field| {
            let current = self
                .plane(field)
                .ok_or("GFS hour lacks a required average")?;
            let hours = self
                .lead
                .checked_sub(current.start)
                .filter(|h| (1..=6).contains(h))
                .ok_or("GFS hour has an invalid average interval")?;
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
            Ok::<_, String>((current, before, hours))
        };
        let precip = interval(Field::Precip)?;
        let sun = interval(Field::Sun)?;
        let required = |field| self.plane(field).expect("required GFS plane");
        let land_plane = required(Field::Land);
        let humidity = required(Field::Humidity);
        let cloud = required(Field::Cloud);
        let forcing_at = |i: usize, land: bool| {
            let at = |field| required(field).values[i];
            let height = at(Field::Height);
            if !(f64::from(Z_MIN)..=f64::from(Z_MAX)).contains(&height) {
                return None;
            }
            let u = at(Field::U);
            let v = at(Field::V);
            let actual = [
                (snow::F_T2M, at(Field::Air) - 273.15, 0.0),
                (snow::F_TD, at(Field::Dew) - 273.15, 0.0),
                (snow::F_WIND, (u * u + v * v).sqrt(), 0.0),
                (snow::F_TSURF, at(Field::Surface) - 273.15, 0.0),
                (snow::F_ZFREEZE, at(Field::Freezing), 0.0),
                (
                    snow::F_DEPTH,
                    sea_snow_depth(land, at(Field::Depth)) * 1000.0,
                    0.0,
                ),
                (snow::F_RH, humidity.values[i], humidity.error),
                (snow::F_CLOUD, cloud.values[i], cloud.error),
                (
                    snow::F_PRECIP,
                    hourly_mean(precip, i, PRECIP_KERNEL)? * 3600.0,
                    0.0,
                ),
                (snow::F_SW, hourly_mean(sun, i, SUN_KERNEL)?, 0.0),
            ];
            let mut fields = [MISSING; NF];
            // TW and SNOWWE are absent: snow.rs estimates wet bulb and phases the precipitation.
            for (field, value, error) in actual {
                fields[field] = pack_value(field, value, error)?;
            }
            Some(Forcing {
                z_cell: height.round() as i16,
                fields,
            })
        };
        let points: Vec<Point> = land_plane
            .values
            .iter()
            .enumerate()
            .map(|(i, &land)| {
                let land = clamp_packed(land, 0.0, 1.0, land_plane.error).map(|v| v >= 0.5);
                Point {
                    land,
                    forcing: land.and_then(|land| forcing_at(i, land)),
                }
            })
            .collect();
        let depth = required(Field::Depth);
        let sea_snod_zero_points =
            count_once_per_pole(|i| points[i].land == Some(false) && depth.values[i].is_nan());
        let mut grid = GfsGrid::new(points)
            .map_err(|e| format!("GFS {} f{:03}: {e}", self.cycle, self.lead))?;
        grid.failures.sea_snod_zero_points = sea_snod_zero_points;
        Ok(grid)
    }

    fn plane(&self, field: Field) -> Option<&Plane> {
        self.planes[field as usize].as_ref()
    }
}

/// Kernel units per native unit of each recovered hourly mean: 0.01 mm per kg m-2 s-1 held
/// for an hour, and 1 W/m2 per W/m2.
const PRECIP_KERNEL: f64 = 3600.0 * snowpack::F_SCALE[snow::F_PRECIP];
const SUN_KERNEL: f64 = snowpack::F_SCALE[snow::F_SW];

/// Recover the mean over (lead-1, lead] from the interval means ending at lead and lead-1.
/// `kernel` converts the native unit to kernel units (PRECIP_KERNEL or SUN_KERNEL).
fn hourly_mean(
    (current, before, hours): (&Plane, Option<&Plane>, u8),
    i: usize,
    kernel: f64,
) -> Option<f64> {
    let value = current.values[i];
    if !value.is_finite() || value < 0.0 {
        return None;
    }
    let Some(before) = before else {
        return Some(value);
    };
    let previous = before.values[i];
    let now_weight = f64::from(hours);
    let before_weight = f64::from(hours - 1);
    let value_hour = value * now_weight - previous * before_weight;
    let error = current.error * now_weight + before.error * before_weight;
    // A negative recovered hour reads as 0 if the cancellation is within the combined GRIB
    // packing error, or if it is under half an output step: it rounds (half away from zero) to 0
    // in kernel units, so 0.5 W/m2 or 0.005 mm itself is still rejected. GFS lead-to-lead means
    // are inconsistent beyond the packing error. In the 2026-12-01 00Z f002-f006 replay, every
    // recovered DSWRF hour was short by at most 0.04 * (h - 1) W/m2 and PRATE by 0.005 mm/h.
    // These shortfalls occur at dry/dark points. Larger negatives are still rejected.
    let within_error = value_hour >= -error;
    let rounds_to_zero = (value_hour * kernel).round() == 0.0;
    if !previous.is_finite()
        || previous < 0.0
        || !value_hour.is_finite()
        || !(within_error || rounds_to_zero)
    {
        return None;
    }
    Some(value_hour.max(0.0))
}

impl GfsGrid {
    fn new(points: Vec<Point>) -> Result<Self, String> {
        let (north, rest) = points.split_at(NI);
        let (interior, south) = rest.split_at(rest.len() - NI);
        let mut point_tally = FailureTally::default();
        for point in interior {
            point_tally.add(point.failure());
        }
        for pole in [north, south] {
            point_tally.add(pole.iter().filter_map(Point::failure).max());
        }
        let bad_points = point_tally.land_or_unknown;
        let bad_sea_points = point_tally.sea;
        let mut grid = Self {
            points,
            failures: GfsFailureCounts::default(),
        };
        let mut cell_tally = FailureTally::default();
        if bad_points + bad_sea_points > 0 {
            for cj in 0..NJ - 1 {
                let mut pole_failure = None;
                for ci in 0..NI {
                    let corners = grid.cell_points(ci, cj);
                    let is_sea = corners.iter().all(|point| point.land == Some(false));
                    let failure = |points: &[&Point]| {
                        points
                            .iter()
                            .filter_map(|point| point.failure())
                            .filter(|&failure| is_sea || failure == Failure::LandOrUnknown)
                            .max()
                    };
                    let all = failure(&corners);
                    let away_from_pole = match cj {
                        0 => failure(&corners[2..]),
                        row if row == NJ - 2 => failure(&corners[..2]),
                        _ => all,
                    };
                    // Count a cell normally if its failure would survive without the pole.
                    // Collapse the remaining copies of the same pole failure.
                    if away_from_pole.is_some() {
                        cell_tally.add(away_from_pole);
                    } else {
                        pole_failure = pole_failure.max(all);
                    }
                }
                cell_tally.add(pole_failure);
            }
        }
        let bad_cells = cell_tally.land_or_unknown;
        let bad_sea_cells = cell_tally.sea;
        if bad_points * 1000 > UNIQUE_POINTS * MAX_BAD_PERMILLE
            || bad_cells * 1000 > CELLS * MAX_BAD_PERMILLE
        {
            return Err(format!(
                "{bad_points}/{UNIQUE_POINTS} rejected points, {bad_cells}/{CELLS} rejected cells; limit {MAX_BAD_PERMILLE} per 1,000 each ({bad_sea_points} sea points and {bad_sea_cells} sea cells excluded)"
            ));
        }
        grid.failures = GfsFailureCounts {
            bad_points,
            bad_cells,
            bad_sea_points,
            bad_sea_cells,
            sea_snod_zero_points: 0,
        };
        Ok(grid)
    }

    /// Report these counts with the source cycle and lead, including on accepted grids.
    pub fn failure_counts(&self) -> GfsFailureCounts {
        self.failures
    }

    /// Cell coordinates follow snowpack's NW origin at 90N, 180W. Average the
    /// quantized land corners, or all four corners at sea, in NW, NE, SW, SE order.
    /// Round ties away from zero and skip allowed missing values for each field.
    /// An invalid mask or rejected contributing point makes the cell None.
    /// The hour and month both come from the cell's local date and time.
    pub fn cell(
        &self,
        ci: u16,
        cj: u16,
        local_hour: u8,
        local_month: u8,
    ) -> Result<Option<GfsCell>, String> {
        let (ci, cj) = (usize::from(ci), usize::from(cj));
        if ci >= NI || cj >= NJ - 1 || local_hour > 23 || !(1..=12).contains(&local_month) {
            return Err("invalid GFS cell or local calendar".into());
        }
        let Some((is_sea, corners)) = self.cell_corners(ci, cj) else {
            return Ok(None);
        };
        let mut sums = [0; NF];
        let mut counts = [0; NF];
        let (mut count, mut height) = (0, 0);
        for point in corners.into_iter().flatten() {
            count += 1;
            height += i32::from(point.z_cell);
            for (f, &v) in point.fields.iter().enumerate() {
                if v != MISSING {
                    sums[f] += v;
                    counts[f] += 1;
                }
            }
        }
        let mut fields = [MISSING; NF];
        for f in 0..NF {
            if counts[f] != 0 {
                fields[f] = mean(sums[f], counts[f]);
            }
        }
        fields[snow::F_HOUR] = i32::from(local_hour);
        fields[snow::F_MONTH] = i32::from(local_month);
        Ok(Some(GfsCell {
            forcing: Forcing {
                z_cell: mean(height, count) as i16,
                fields,
            },
            is_sea,
        }))
    }

    fn cell_points(&self, ci: usize, cj: usize) -> [&Point; 4] {
        let west = (ci + NI / 2) % NI;
        let east = (west + 1) % NI;
        [(cj, west), (cj, east), (cj + 1, west), (cj + 1, east)]
            .map(|(row, col)| &self.points[row * NI + col])
    }

    fn cell_corners(&self, ci: usize, cj: usize) -> Option<(bool, [Option<&Forcing>; 4])> {
        let corners = self.cell_points(ci, cj);
        if corners.iter().any(|point| point.land.is_none()) {
            return None;
        }
        let is_sea = corners.iter().all(|point| point.land == Some(false));
        let mut selected = [None; 4];
        for (slot, point) in selected.iter_mut().zip(corners) {
            if is_sea || point.land == Some(true) {
                *slot = Some(point.forcing.as_ref()?);
            }
        }
        Some((is_sea, selected))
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
