use super::{grid::*, CloudRange, Field, Model, Plan, Unit, INVALID_SAMPLE, MISSING_SAMPLE};
use crate::{
    snowpack::{h0_parse, quantize_scaled},
    snowpack_inputs::{clamp_packed, GribMessage},
};
use std::collections::BTreeMap;

const NO_CLOUD_HEIGHT_SAMPLE: i32 = i32::MIN + 2;
const NO_CLOUD_HEIGHT_METRES: f64 = -5000.0;

pub(super) fn validate(
    plan: &Plan,
    range: &CloudRange,
    grib: GribMessage<'_>,
) -> Result<(), String> {
    let id = grib.section(1);
    if id.len() != 21
        || be16(id, 5) != 7
        || stamp(&id[12..19]) != Some(plan.cycle)
        || id[17..19] != [0, 0]
    {
        return Err("unexpected GRIB centre or run time".into());
    }
    validate_grid(plan.model, grib.section(3))?;
    let product = grib.section(4);
    let spec = range.spec;
    if product.len() != if spec.average { 58 } else { 34 }
        || grib.discipline() != 0
        || be16(product, 5) != 0
        || be16(product, 7) != if spec.average { 8 } else { 0 }
        || product[9..11] != [spec.category, spec.number]
        || product[22] != spec.surface
        || product[28] != 255
        || product[17] != 1
        || be32(product, 18) != u32::from(range.start_hour)
    {
        return Err("unexpected GRIB parameter, level or forecast interval".into());
    }
    let process = [id[11], id[20], product[11]];
    // Forecasts use start-of-forecast, forecast product, forecast process.
    // The HRRR f00 inventory may also describe an analysis.
    if process != [1, 1, 2] && !(plan.lead == 0 && process == [0, 0, 0]) {
        return Err(
            "unexpected GRIB reference time significance, data type or generating process".into(),
        );
    }
    if let Field::PressureCover(mb) = spec.field {
        let scale = product[23];
        let mut numerator = u64::from(be32(product, 24));
        let mut expected = u64::from(mb) * 100;
        let value = if scale & 128 == 0 {
            &mut expected
        } else {
            &mut numerator
        };
        *value = 10_u64
            .checked_pow(u32::from(scale & 127))
            .and_then(|power| value.checked_mul(power))
            .ok_or("invalid GRIB isobaric scale")?;
        if numerator != expected {
            return Err("unexpected GRIB isobaric level".into());
        }
    }
    if spec.average
        && (product[39..41] != [0, 0]
            || stamp(&product[34..41]).and_then(|stamp| h0_parse(&stamp.to_string()))
                != Some(plan.valid_unix / 3600)
            || product[41] != 1
            || product[46] != 0
            || product[48] != 1
            || be32(product, 49) != u32::from(plan.lead - range.start_hour))
    {
        return Err("unexpected GRIB average window".into());
    }
    Ok(())
}

fn validate_grid(model: Model, grid: &[u8]) -> Result<(), String> {
    let valid = match model {
        Model::Gfs => {
            grid.len() == 72
                && be16(grid, 12) == 0
                && be32(grid, 38) == 0
                && be32(grid, 46) == 90_000_000
                && be32(grid, 50) == 0
                && be32(grid, 55) == (0x8000_0000 | 90_000_000)
                && be32(grid, 59) == 359_750_000
                && be32(grid, 63) == GLOBAL_GRID.dlon
                && be32(grid, 67) == GLOBAL_GRID.dlat
                && grid[71] == 0
        }
        Model::Hrrr => {
            grid.len() == 81
                && be16(grid, 12) == 30
                && grid[14] == 6
                && be32(grid, 38) == HRRR_FIRST_LAT
                && be32(grid, 42) == HRRR_FIRST_LON
                && be32(grid, 47) == HRRR_LAD
                && be32(grid, 51) == HRRR_LOV
                && be32(grid, 55) == HRRR_STEP_MM as u32
                && be32(grid, 59) == HRRR_STEP_MM as u32
                && grid[63..65] == [0, 64]
                && be32(grid, 65) == HRRR_LAD
                && be32(grid, 69) == HRRR_LAD
                && be32(grid, 73) == 0
                && be32(grid, 77) == 0
        }
    };
    let (nx, ny) = model.native_shape();
    if !valid
        || grid[5] != 0
        || grid[10..12] != [0, 0]
        || be32(grid, 6) != (nx * ny) as u32
        || be32(grid, 30) != nx as u32
        || be32(grid, 34) != ny as u32
    {
        return Err(format!(
            "unexpected {} GRIB grid shape or geometry",
            model.name()
        ));
    }
    Ok(())
}

fn stamp(bytes: &[u8]) -> Option<u32> {
    let year = u32::from(be16(bytes, 0));
    let [month, day, hour] = [bytes[2], bytes[3], bytes[4]].map(u32::from);
    if year > 2199 || !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 {
        return None;
    }
    Some(((year * 100 + month) * 100 + day) * 100 + hour)
}

pub(super) fn be16(bytes: &[u8], start: usize) -> u16 {
    u16::from_be_bytes(bytes[start..start + 2].try_into().unwrap())
}

pub(super) fn be32(bytes: &[u8], start: usize) -> u32 {
    u32::from_be_bytes(bytes[start..start + 4].try_into().unwrap())
}

pub(super) fn quantize(unit: Unit, values: Vec<f64>, error: f64) -> Result<Vec<i32>, String> {
    if !error.is_finite() || error < 0.0 {
        return Err("invalid GRIB packing error".into());
    }
    let (scale, lo, hi, max_error) = match unit {
        Unit::Cover => (2.5, 0, 250, 1.0),
        Unit::Pascals => (1.0, 0, 110_000, 100.0),
        Unit::Metres | Unit::CloudMetres => (1.0, -1000, 50_000, 10.0),
    };
    let error = error.min(max_error);
    Ok(values
        .into_iter()
        .map(|value| {
            if value.is_nan() || (matches!(unit, Unit::Pascals) && value == 0.0) {
                return MISSING_SAMPLE;
            }
            if matches!(unit, Unit::CloudMetres)
                && value.is_finite()
                && value <= NO_CLOUD_HEIGHT_METRES + error
            {
                return NO_CLOUD_HEIGHT_SAMPLE;
            }
            clamp_packed(value, f64::from(lo) / scale, f64::from(hi) / scale, error)
                .and_then(|v| quantize_scaled(v, scale, lo, hi))
                .unwrap_or(INVALID_SAMPLE)
        })
        .collect())
}

pub(super) fn resolve_no_cloud_heights(planes: &mut BTreeMap<Field, Vec<i32>>) {
    // The GRIB fields may arrive before the covers. Base and top describe the
    // whole column, so a sentinel also makes sense when all named covers are zero.
    for field in [Field::Base, Field::Top] {
        let mut heights = planes.remove(&field).unwrap();
        let [total, low, mid, high] =
            [Field::Total, Field::Low, Field::Mid, Field::High].map(|f| &planes[&f]);
        for (i, height) in heights.iter_mut().enumerate() {
            if *height == NO_CLOUD_HEIGHT_SAMPLE {
                *height = if total[i] == 0 || [low[i], mid[i], high[i]] == [0; 3] {
                    MISSING_SAMPLE
                } else {
                    INVALID_SAMPLE
                };
            }
        }
        planes.insert(field, heights);
    }
}
