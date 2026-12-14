use super::{CloudRange, Field, Model, Plan, Unit};
use crate::{snowpack::h0_parse, snowpack_inputs::Inventory};
use sha2::{Digest, Sha256};

#[derive(Clone, Copy)]
pub(super) struct Spec {
    pub field: Field,
    pub parameter: &'static str,
    pub level: &'static str,
    pub unit: Unit,
    pub category: u8,
    pub number: u8,
    pub surface: u8,
    pub average: bool,
}

const COVERS: [Spec; 4] = [
    cover(Field::Total, "TCDC", "entire atmosphere", 1, 10),
    cover(Field::Low, "LCDC", "low cloud layer", 3, 214),
    cover(Field::Mid, "MCDC", "middle cloud layer", 4, 224),
    cover(Field::High, "HCDC", "high cloud layer", 5, 234),
];
const GFS_DECKS: [Spec; 6] = [
    pressure(Field::LowBase, "low cloud bottom level", 212),
    pressure(Field::LowTop, "low cloud top level", 213),
    pressure(Field::MidBase, "middle cloud bottom level", 222),
    pressure(Field::MidTop, "middle cloud top level", 223),
    pressure(Field::HighBase, "high cloud bottom level", 232),
    pressure(Field::HighTop, "high cloud top level", 233),
];
const HRRR_HEIGHTS: [Spec; 4] = [
    height(Field::Base, "cloud base", 2),
    height(Field::Top, "cloud top", 3),
    height(Field::Ceiling, "cloud ceiling", 215),
    Spec {
        field: Field::EchoTop,
        parameter: "RETOP",
        level: "cloud top",
        unit: Unit::Metres,
        category: 16,
        number: 3,
        surface: 3,
        average: false,
    },
];

// All pressure levels carrying TCDC in the Dec 1, 2026 pgrb2.0p25 f003 inventory.
const GFS_LEVELS: [(u16, &str); 22] = [
    (50, "50 mb"),
    (100, "100 mb"),
    (150, "150 mb"),
    (200, "200 mb"),
    (250, "250 mb"),
    (300, "300 mb"),
    (350, "350 mb"),
    (400, "400 mb"),
    (450, "450 mb"),
    (500, "500 mb"),
    (550, "550 mb"),
    (600, "600 mb"),
    (650, "650 mb"),
    (700, "700 mb"),
    (750, "750 mb"),
    (800, "800 mb"),
    (850, "850 mb"),
    (900, "900 mb"),
    (925, "925 mb"),
    (950, "950 mb"),
    (975, "975 mb"),
    (1000, "1000 mb"),
];

const fn cover(
    field: Field,
    parameter: &'static str,
    level: &'static str,
    number: u8,
    surface: u8,
) -> Spec {
    Spec {
        field,
        parameter,
        level,
        unit: Unit::Cover,
        category: 6,
        number,
        surface,
        average: false,
    }
}

const fn pressure(field: Field, level: &'static str, surface: u8) -> Spec {
    Spec {
        field,
        parameter: "PRES",
        level,
        unit: Unit::Pascals,
        category: 3,
        number: 0,
        surface,
        average: true,
    }
}

const fn height(field: Field, level: &'static str, surface: u8) -> Spec {
    Spec {
        field,
        parameter: "HGT",
        level,
        unit: if matches!(field, Field::Base | Field::Top) {
            Unit::CloudMetres
        } else {
            Unit::Metres
        },
        category: 3,
        number: 5,
        surface,
        average: false,
    }
}

/// Plan inclusive ranges from the complete inventory and its GRIB object's length.
/// Cycle is YYYYMMDDHH UTC. Optional GFS pressure-level covers are picked when present.
pub fn plan(
    model: Model,
    cycle: u32,
    lead: u16,
    idx: &[u8],
    object_len: u64,
    pressure_covers: bool,
) -> Result<Plan, String> {
    match model {
        Model::Gfs if !(1..=384).contains(&lead) || cycle % 100 % 6 != 0 => {
            return Err("GFS requires a synoptic run and a lead in 1..=384".into());
        }
        Model::Hrrr if lead > 48 || pressure_covers => {
            return Err("HRRR requires a lead in 0..=48 and has no isobaric cover option".into());
        }
        _ => {}
    }
    let run_hour = h0_parse(&cycle.to_string()).ok_or("invalid model run initialization")?;
    let bucket = run_hour + u32::from(lead);
    let valid_unix = bucket
        .checked_mul(3600)
        .ok_or("valid hour exceeds MOD1 time range")?;
    let inventory = Inventory::parse(model.name(), cycle, idx, object_len)?;
    let instant = if lead == 0 {
        "anl".to_owned()
    } else {
        format!("{lead} hour fcst")
    };
    let average_end = format!("-{lead} hour ave fcst");
    let mut ranges = Vec::new();
    let heights: &[Spec] = match model {
        Model::Gfs => &GFS_DECKS,
        Model::Hrrr => &HRRR_HEIGHTS,
    };
    let optional = GFS_LEVELS
        .into_iter()
        .filter(|_| pressure_covers)
        .map(|(mb, level)| cover(Field::PressureCover(mb), "TCDC", level, 1, 100));
    for spec in COVERS
        .into_iter()
        .chain(heights.iter().copied())
        .chain(optional)
    {
        let selection = inventory.select(spec.parameter, spec.level, |time| {
            if spec.average {
                time.strip_suffix(&average_end)
                    .and_then(|s| s.parse::<u16>().ok())
                    .filter(|&start| start < lead)
            } else {
                (time == instant).then_some(lead)
            }
        })?;
        if let Some(range) = selection {
            ranges.push(CloudRange {
                field: spec.field,
                parameter: spec.parameter,
                level: spec.level,
                first: range.first,
                last: range.last,
                start_hour: range.start_hour,
                spec,
            });
        } else if !matches!(spec.field, Field::PressureCover(_)) {
            return Err(format!(
                "{} f{lead:03} has no {} {} of the expected interval",
                model.name(),
                spec.parameter,
                spec.level
            ));
        }
    }
    ranges.sort_unstable_by_key(|range| range.first);
    let mut source_digest = Sha256::new();
    source_digest.update(b"cloudmodel-source-v1\0");
    source_digest.update((idx.len() as u64).to_le_bytes());
    source_digest.update(idx);
    source_digest.update(object_len.to_le_bytes());
    Ok(Plan {
        model,
        cycle,
        lead,
        run_init_unix: run_hour * 3600,
        valid_unix,
        ranges,
        source_digest,
    })
}
