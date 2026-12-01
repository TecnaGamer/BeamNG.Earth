//! Offline GFS and HRRR cloud input adapters. The feature lives in earthfast to
//! share the snowpack inventory and pinned ecCodes loader. wxsky_frames owns the
//! integer wire codec. The caller supplies range bytes and catalogue provenance.
//! Call Eccodes::verify_after before publishing, and retain its source hashes.

mod grib;
mod grid;
mod inventory;
mod isa;

use crate::snowpack_inputs::{Eccodes, GribMessage, MAX_BAD_PERMILLE};
use std::collections::BTreeMap;
use wxsky_frames::{
    quantize_top, Frame, Header, ModPixel, Pixel, SourceInput, Tile, Vector, BLOCK_PX,
};

pub use grid::{CONUS_GRID, GLOBAL_GRID};
pub use inventory::plan;
pub use isa::pressure_height_metres;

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
}

pub struct DecodedHour {
    model: Model,
    run_init_unix: u32,
    valid_unix: u32,
    planes: BTreeMap<Field, Vec<i32>>,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct FailureCounts {
    pub native_points: usize,
    /// Distinct native points with missing required or physically invalid inputs.
    pub bad_points: usize,
}

pub struct BuiltFrame {
    pub frame: Frame<ModPixel>,
    pub failure_counts: FailureCounts,
}

impl Plan {
    pub fn ranges(&self) -> &[CloudRange] {
        &self.ranges
    }

    /// Decode in byte order using the pinned J2a ecCodes loader. The range
    /// provider must pin all responses to the indexed object.
    pub fn decode(
        &self,
        decoder: &Eccodes,
        read_range: impl FnMut(&CloudRange) -> Result<Vec<u8>, String>,
    ) -> Result<DecodedHour, String> {
        self.decode_with(read_range, |message, points| {
            let handle = decoder.message(message)?;
            Ok((handle.values(points)?, handle.double(c"packingError")?))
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
        Ok(DecodedHour {
            model: self.model,
            run_init_unix: self.run_init_unix,
            valid_unix: self.valid_unix,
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

    /// Make a MOD1 frame with one input record for the source object. The caller
    /// supplies the domain and source IDs from its catalogue and the input digest.
    pub fn build(
        &self,
        domain: u8,
        source_id: u8,
        input_sha256: [u8; 32],
    ) -> Result<BuiltFrame, String> {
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
            sha256: input_sha256,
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
        let native_points = nx * ny;
        let mut bad_points = 0;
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
            Model::Hrrr => &[Field::Base, Field::Top, Field::Ceiling, Field::EchoTop],
        };
        let shape: Vec<_> = shape_fields
            .iter()
            .map(|field| &self.planes[field])
            .collect();
        let mut pixels = Vec::with_capacity(native_points);
        for i in 0..native_points {
            let [tot, low, mid, high] =
                covers.map(|plane| u8::try_from(plane[i]).unwrap_or(u8::MAX));
            let geometry = match self.model {
                Model::Gfs => {
                    gfs_layers(tot, [low, mid, high], std::array::from_fn(|n| shape[n][i]))
                }
                Model::Hrrr => {
                    hrrr_layers(tot, [low, mid, high], std::array::from_fn(|n| shape[n][i]))
                }
            };
            let pixel = match geometry {
                Some(([low, mid, high], top))
                    if [tot, low, mid, high].into_iter().all(|cover| cover <= 250) =>
                {
                    ModPixel {
                        low,
                        mid,
                        high,
                        tot,
                        top: quantize_top(top),
                        cv: 0,
                    }
                }
                _ => {
                    bad_points += 1;
                    ModPixel::NO_COVERAGE
                }
            };
            pixels.push(pixel);
        }
        if bad_points * 1000 > native_points * MAX_BAD_PERMILLE {
            return Err(format!(
                "{} has {bad_points}/{native_points} bad cloud points, above {MAX_BAD_PERMILLE} permille",
                self.model.name()
            ));
        }
        Ok((
            pixels,
            FailureCounts {
                native_points,
                bad_points,
            },
        ))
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

fn gfs_layers(tot: u8, covers: [u8; 3], pressures: [i32; 6]) -> Option<([u8; 3], Option<i32>)> {
    if pressures.contains(&INVALID_SAMPLE) {
        return None;
    }
    if tot == 0 && covers == [0; 3] {
        return Some((covers, None));
    }
    let mut layers = [0; 3];
    let mut column_top = None;
    for (i, cover) in covers.into_iter().enumerate() {
        if cover == 0 {
            continue;
        }
        let base = pressure_height_metres(pressures[i * 2])?;
        let top = pressure_height_metres(pressures[i * 2 + 1])?;
        if base > top {
            return None;
        }
        for layer in &mut layers[band(base)..=band(top)] {
            *layer = (*layer).max(cover);
        }
        column_top = column_top.max(Some(top));
    }
    let top = if tot == 0 { None } else { Some(column_top?) };
    Some((layers, top))
}

fn hrrr_layers(
    tot: u8,
    mut covers: [u8; 3],
    [base, top, ceiling, echo_top]: [i32; 4],
) -> Option<([u8; 3], Option<i32>)> {
    if [base, top, ceiling, echo_top].contains(&INVALID_SAMPLE) {
        return None;
    }
    if tot == 0 {
        return Some((covers, None));
    }
    if base == MISSING_SAMPLE || top == MISSING_SAMPLE || base > top {
        return None;
    }
    // HRRR publishes one base and top for the whole column. They locate its
    // cover unambiguously only when the complete column is in one common band.
    if band(base) == band(top) {
        let cover = *covers.iter().max().unwrap();
        covers = [0; 3];
        covers[band(top)] = cover;
    }
    Some((covers, Some(top)))
}

#[cfg(test)]
mod tests;
