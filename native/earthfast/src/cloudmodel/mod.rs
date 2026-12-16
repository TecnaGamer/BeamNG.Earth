//! Offline GFS and HRRR cloud input adapters. The feature lives in earthfast to
//! share the snowpack inventory and pinned ecCodes loader. wxsky_frames owns the
//! integer wire codec. The caller supplies range bytes and catalogue IDs.
//! Call Eccodes::verify_after before publishing, and retain its source hashes.

mod grib;
mod grid;
mod inventory;
mod isa;

use crate::snowpack_inputs::{Eccodes, GribMessage, MAX_BAD_PERMILLE};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use wxsky_frames::{
    quantize_top, Frame, Header, ModPixel, Pixel, SourceInput, Tile, Vector, BLOCK_PX,
};

pub use grid::{CONUS_GRID, GLOBAL_GRID};
pub use inventory::plan;
pub use isa::pressure_height_metres;

/// Include this in relay cache keys. Bump it when range selection, input digest,
/// validation, quantization, mapping, or any MOD1 output semantics change.
pub const ADAPTER_VERSION: u32 = 3;

pub const MISSING_SAMPLE: i32 = i32::MIN;
pub const INVALID_SAMPLE: i32 = i32::MIN + 1;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Model {
    Gfs,
    Hrrr,
}

impl Model {
    fn name(self) -> &'static str {
        match self {
            Self::Gfs => "GFS",
            Self::Hrrr => "HRRR",
        }
    }

    /// Native GRIB (columns, rows). Values are in the source's scan order.
    pub fn native_shape(self) -> (usize, usize) {
        match self {
            Self::Gfs => (grid::GFS_NX, grid::GFS_NY),
            Self::Hrrr => (grid::HRRR_NX, grid::HRRR_NY),
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Field {
    Total,
    Low,
    Mid,
    High,
    LowBase,
    LowTop,
    MidBase,
    MidTop,
    HighBase,
    HighTop,
    Base,
    Top,
    Ceiling,
    EchoTop,
    /// Optional TCDC at an isobaric level in hPa.
    PressureCover(u16),
}

#[derive(Clone, Copy)]
enum Unit {
    Cover,
    Pascals,
    Metres,
    CloudMetres,
}

/// One inclusive range in the source object. Its length must match the GRIB
/// message length and the bytes returned by the caller.
#[derive(Clone, Copy)]
pub struct CloudRange {
    pub field: Field,
    pub parameter: &'static str,
    pub level: &'static str,
    pub first: u64,
    pub last: u64,
    pub start_hour: u16,
    spec: inventory::Spec,
}

pub struct Plan {
    model: Model,
    cycle: u32,
    lead: u16,
    run_init_unix: u32,
    valid_unix: u32,
    ranges: Vec<CloudRange>,
    source_digest: Sha256,
}

pub struct DecodedHour {
    model: Model,
    run_init_unix: u32,
    valid_unix: u32,
    source_sha256: [u8; 32],
    planes: BTreeMap<Field, Vec<i32>>,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct FailureCounts {
    /// Unique source locations, with each GFS pole counted once.
    pub native_points: usize,
    /// Distinct native points with missing required or physically invalid inputs.
    pub bad_points: usize,
    /// Accepted cloudy locations with no top height. Informational only.
    pub no_top_points: usize,
    /// Accepted locations with a cloudy deck (GFS) or column (HRRR) whose base or
    /// top is missing. Its cover stays in its nominal band. Informational only.
    pub no_geometry_points: usize,
}

pub struct BuiltFrame {
    pub frame: Frame<ModPixel>,
    pub failure_counts: FailureCounts,
}

impl Plan {
    pub fn ranges(&self) -> &[CloudRange] {
        &self.ranges
    }

    /// Decode in object order using the pinned J2a ecCodes loader. The range
    /// provider must pin all responses to the indexed object. The source digest
    /// covers the inventory, object length, and exact selected messages.
    pub fn decode(
        &self,
        decoder: &Eccodes,
        read_range: impl FnMut(&CloudRange) -> Result<Vec<u8>, String>,
    ) -> Result<DecodedHour, String> {
        self.decode_with(read_range, |message, points| {
            let handle = decoder.message(message)?;
            Ok((handle.values(points)?, handle.packing_error()?))
        })
    }

    fn decode_with(
        &self,
        mut read_range: impl FnMut(&CloudRange) -> Result<Vec<u8>, String>,
        mut values: impl FnMut(GribMessage<'_>, usize) -> Result<(Vec<f64>, f64), String>,
    ) -> Result<DecodedHour, String> {
        let (nx, ny) = self.model.native_shape();
        let points = nx * ny;
        let mut planes = BTreeMap::new();
        let mut source_digest = self.source_digest.clone();
        for range in &self.ranges {
            let plane = (|| {
                let body = read_range(range)?;
                if body.len() as u64 != range.last - range.first + 1 {
                    return Err("received the wrong number of range bytes".into());
                }
                let message = GribMessage::parse(&body)?;
                grib::validate(self, range, message)?;
                let (values, error) = values(message, points)?;
                if values.len() != points {
                    return Err("decoded grid has the wrong length".into());
                }
                source_digest.update(range.first.to_le_bytes());
                source_digest.update(range.last.to_le_bytes());
                source_digest.update(&body);
                grib::quantize(range.spec.unit, values, error)
            })()
            .map_err(|error: String| {
                format!(
                    "{} {} {} at {}-{}: {error}",
                    self.model.name(),
                    range.parameter,
                    range.level,
                    range.first,
                    range.last
                )
            })?;
            planes.insert(range.field, plane);
        }
        if self.model == Model::Hrrr {
            grib::resolve_no_cloud_heights(&mut planes);
        }
        Ok(DecodedHour {
            model: self.model,
            run_init_unix: self.run_init_unix,
            valid_unix: self.valid_unix,
            source_sha256: source_digest.finalize().into(),
            planes,
        })
    }
}

impl DecodedHour {
    /// Quantized source values. Covers are in MOD1 fraction units, pressures in
    /// Pa, and heights in MSL metres, with MISSING_SAMPLE and INVALID_SAMPLE sentinels.
    pub fn plane(&self, field: Field) -> Option<&[i32]> {
        self.planes.get(&field).map(Vec::as_slice)
    }

    /// SHA-256 over `cloudmodel-source-v1\0`, the inventory length, the raw
    /// inventory, and the object length, followed by each selected range's
    /// inclusive start, end, and exact bytes in object order. Integers are
    /// little-endian u64.
    pub fn source_sha256(&self) -> [u8; 32] {
        self.source_sha256
    }

    /// Make a MOD1 frame with one input record using the digest from decoding.
    /// The caller supplies the domain and source IDs from its catalogue.
    pub fn build(&self, domain: u8, source_id: u8) -> Result<BuiltFrame, String> {
        if !(1..=254).contains(&source_id) {
            return Err("invalid MOD1 source ID".into());
        }
        let header = Header {
            domain,
            bucket: self.valid_unix / 3600,
            run_init_unix: self.run_init_unix,
            grid: match self.model {
                Model::Gfs => GLOBAL_GRID,
                Model::Hrrr => CONUS_GRID,
            },
        };
        let (mx, my) = header
            .auxiliary_dimensions::<ModPixel>()
            .map_err(|error| error.to_string())?;
        let inputs = vec![SourceInput {
            source_id,
            valid_unix: self.valid_unix,
            sha256: self.source_sha256,
        }];
        let (native, failure_counts) = self.native_pixels()?;
        let lambert = match self.model {
            Model::Gfs => None,
            Model::Hrrr => Some(grid::LambertLookup::new()),
        };
        let nx = usize::from(header.grid.nx);
        let ny = usize::from(header.grid.ny);
        let bx = nx.div_ceil(BLOCK_PX);
        let by = ny.div_ceil(BLOCK_PX);
        let mut tiles = Vec::with_capacity(bx * by);
        for tile_row in 0..by {
            for tile_col in 0..bx {
                tiles.push(Tile::from_fn(|row, col| {
                    let row = tile_row * BLOCK_PX + row;
                    let col = tile_col * BLOCK_PX + col;
                    if row >= ny || col >= nx {
                        return ModPixel::NO_COVERAGE;
                    }
                    let index = match &lambert {
                        None => Some(grid::gfs_index(row, col)),
                        Some(lookup) => lookup.index(row, col),
                    };
                    index.map_or(ModPixel::NO_COVERAGE, |i| native[i])
                }));
            }
        }
        let frame = Frame {
            header,
            inputs,
            tiles,
            vectors: vec![Vector::MISSING; mx * my],
        };
        Ok(BuiltFrame {
            frame,
            failure_counts,
        })
    }

    fn native_pixels(&self) -> Result<(Vec<ModPixel>, FailureCounts), String> {
        let (nx, ny) = self.model.native_shape();
        let mut counts = FailureCounts {
            native_points: match self.model {
                Model::Gfs => nx * (ny - 2) + 2,
                Model::Hrrr => nx * ny,
            },
            ..FailureCounts::default()
        };
        let covers =
            [Field::Total, Field::Low, Field::Mid, Field::High].map(|field| &self.planes[&field]);
        let shape_fields: &[Field] = match self.model {
            Model::Gfs => &[
                Field::LowBase,
                Field::LowTop,
                Field::MidBase,
                Field::MidTop,
                Field::HighBase,
                Field::HighTop,
            ],
            Model::Hrrr => &[Field::Base, Field::Top],
        };
        let shape: Vec<_> = shape_fields
            .iter()
            .map(|field| &self.planes[field])
            .collect();
        let mut pixels = Vec::with_capacity(nx * ny);
        for row in 0..ny {
            let mut bad = 0;
            let mut no_top = 0;
            let mut no_geometry = 0;
            for i in row * nx..(row + 1) * nx {
                let [tot, low, mid, high] =
                    covers.map(|plane| u8::try_from(plane[i]).unwrap_or(u8::MAX));
                let layers = [low, mid, high];
                let geometry = if [tot, low, mid, high].into_iter().any(|cover| cover > 250) {
                    None
                } else if tot == 0 {
                    Some(Column {
                        layers,
                        top: None,
                        no_geometry: false,
                    })
                } else {
                    match self.model {
                        Model::Gfs => gfs_layers(layers, std::array::from_fn(|n| shape[n][i])),
                        Model::Hrrr => hrrr_layers(layers, [shape[0][i], shape[1][i]]),
                    }
                };
                let pixel = match geometry {
                    Some(Column {
                        layers: [low, mid, high],
                        top,
                        no_geometry: missing,
                    }) => {
                        no_top += usize::from(tot > 0 && top.is_none());
                        no_geometry += usize::from(missing);
                        ModPixel {
                            low,
                            mid,
                            high,
                            tot,
                            top: quantize_top(top),
                            cv: 0,
                        }
                    }
                    None => {
                        bad += 1;
                        ModPixel::NO_COVERAGE
                    }
                };
                pixels.push(pixel);
            }
            if self.model == Model::Gfs && (row == 0 || row == ny - 1) {
                // All cells in this row represent the same source location.
                // A bad copy takes precedence over an accepted copy with no top.
                counts.bad_points += usize::from(bad > 0);
                counts.no_top_points += usize::from(bad == 0 && no_top > 0);
                counts.no_geometry_points += usize::from(bad == 0 && no_geometry > 0);
            } else {
                counts.bad_points += bad;
                counts.no_top_points += no_top;
                counts.no_geometry_points += no_geometry;
            }
        }
        if counts.bad_points * 1000 > counts.native_points * MAX_BAD_PERMILLE {
            return Err(format!(
                "{} has {}/{} bad cloud points, above {MAX_BAD_PERMILLE} permille",
                self.model.name(),
                counts.bad_points,
                counts.native_points
            ));
        }
        Ok((pixels, counts))
    }
}

fn band(height: i32) -> usize {
    if height < 2_000 {
        0
    } else if height <= 6_000 {
        1
    } else {
        2
    }
}

/// Band covers for one accepted cloudy location. None from the layer
/// functions means a physically invalid input, which counts as a bad point.
#[derive(Debug, PartialEq, Eq)]
struct Column {
    layers: [u8; 3],
    top: Option<i32>,
    /// A cloudy deck or column had no base or top. Informational only.
    no_geometry: bool,
}

/// GFS deck covers are instantaneous at the valid hour, like the total cover,
/// while NOAA publishes deck base and top pressures only as averages since the
/// last 6-hour bucket start. An averaged pressure is missing where the deck's
/// averaged cover is below ~0.3 %, even when the instantaneous deck is cloudy.
/// That cloudy deck has no geometry: its cover stays in its nominal band
/// (low, mid, high by definition) and it adds no top. A deck with geometry
/// spreads its cover over the bands from its base to its top. The column top
/// is the highest deck top, and is unknown when the highest cloudy deck has no
/// geometry. Only out-of-range or inverted pressures are invalid.
///
/// Measured on the 2026-12-01 00Z f003 object against the instantaneous
/// isobaric TCDC (band maximum of the 22 levels): this scheme's per-band mean
/// absolute error is 11.9/14.7/11.8 %, against 13.6/13.0/12.8 % with every deck
/// in its nominal band and 13.1/14.9/17.1 % with 0-3 h averaged covers. The
/// averaged covers also exceed the instantaneous total at 315,258 points.
fn gfs_layers(covers: [u8; 3], pressures: [i32; 6]) -> Option<Column> {
    let mut layers = [0; 3];
    let mut column_top = None;
    let mut no_geometry = false;
    let mut highest_has_geometry = true;
    for (i, cover) in covers.into_iter().enumerate() {
        if cover == 0 {
            continue;
        }
        let [base, top] = [pressures[i * 2], pressures[i * 2 + 1]];
        if [base, top].contains(&INVALID_SAMPLE) {
            return None;
        }
        if [base, top].contains(&MISSING_SAMPLE) {
            layers[i] = layers[i].max(cover);
            no_geometry = true;
            highest_has_geometry = false;
            continue;
        }
        let base = pressure_height_metres(base)?;
        let top = pressure_height_metres(top)?;
        if base > top {
            return None;
        }
        for layer in &mut layers[band(base)..=band(top)] {
            *layer = (*layer).max(cover);
        }
        column_top = column_top.max(Some(top));
        highest_has_geometry = true;
    }
    Some(Column {
        layers,
        top: column_top.filter(|_| highest_has_geometry),
        no_geometry,
    })
}

fn hrrr_layers(mut covers: [u8; 3], [base, top]: [i32; 2]) -> Option<Column> {
    if [base, top].contains(&INVALID_SAMPLE) {
        return None;
    }
    if [base, top].contains(&MISSING_SAMPLE) {
        return Some(Column {
            layers: covers,
            top: None,
            no_geometry: true,
        });
    }
    if base > top {
        return None;
    }
    // HRRR publishes one base and top for the whole column. They locate its
    // cover unambiguously only when the complete column is in one common band.
    if band(base) == band(top) {
        let cover = *covers.iter().max().unwrap();
        covers = [0; 3];
        covers[band(top)] = cover;
    }
    Some(Column {
        layers: covers,
        top: Some(top),
        no_geometry: false,
    })
}

#[cfg(test)]
mod tests;
