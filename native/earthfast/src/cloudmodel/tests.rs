use super::*;
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{Read, Seek, SeekFrom},
    path::Path,
};

const GFS_CYCLE: u32 = 2026120100;
const HRRR_CYCLE: u32 = 2026120102;
// These MOD1 hashes include the adapter-computed source digest in the input record.
const GFS_GOLDEN: &str = "a5e2eccfc1e7628c08b2b8fd0966ed7d8c3c704d0428031885d6314c70f2dbe4";
const HRRR_GOLDEN: &str = "1bbd907d44d4b511b7bb214b84886296f3bda57f16b34afe8987490f90e478cc";

struct Fixtures {
    plan: Plan,
    grib: Vec<u8>,
    idx: String,
}

impl Fixtures {
    fn new(model: Model) -> Self {
        let (cycle, lead) = match model {
            Model::Gfs => (GFS_CYCLE, 3),
            Model::Hrrr => (HRRR_CYCLE, 1),
        };
        let fields: &[(&str, &str, bool)] = match model {
            Model::Gfs => &[
                ("TCDC", "entire atmosphere", false),
                ("TCDC", "entire atmosphere", true),
                ("LCDC", "low cloud layer", false),
                ("LCDC", "low cloud layer", true),
                ("MCDC", "middle cloud layer", false),
                ("HCDC", "high cloud layer", false),
                ("PRES", "low cloud bottom level", true),
                ("PRES", "low cloud top level", true),
                ("PRES", "middle cloud bottom level", true),
                ("PRES", "middle cloud top level", true),
                ("PRES", "high cloud bottom level", true),
                ("PRES", "high cloud top level", true),
                ("TCDC", "700 mb", false),
            ],
            Model::Hrrr => &[
                ("RETOP", "cloud top", false),
                ("TCDC", "entire atmosphere", false),
                ("LCDC", "low cloud layer", false),
                ("MCDC", "middle cloud layer", false),
                ("HCDC", "high cloud layer", false),
                ("HGT", "cloud ceiling", false),
                ("HGT", "cloud base", false),
                ("HGT", "cloud top", false),
            ],
        };
        let index_record = |i, offset, &(parameter, level, average): &(_, _, bool)| {
            let time = if average {
                format!("0-{lead} hour ave fcst")
            } else {
                format!("{lead} hour fcst")
            };
            format!("{}:{offset}:d={cycle}:{parameter}:{level}:{time}:\n", i + 1)
        };
        let draft: String = fields
            .iter()
            .enumerate()
            .map(|(i, field)| index_record(i, i, field))
            .collect();
        let draft_plan = plan(
            model,
            cycle,
            lead,
            draft.as_bytes(),
            fields.len() as u64,
            model == Model::Gfs,
        )
        .unwrap();
        let mut grib = Vec::new();
        let mut idx = String::new();
        for (i, field) in fields.iter().enumerate() {
            idx.push_str(&index_record(i, grib.len(), field));
            let selected = draft_plan
                .ranges()
                .iter()
                .find(|range| range.first == i as u64);
            if let Some(range) = selected {
                grib.extend(message(&draft_plan, range));
            } else {
                // Deliberately unselected decoy, whose offset still bounds the prior range.
                grib.push(255);
            }
        }
        let plan = plan(
            model,
            cycle,
            lead,
            idx.as_bytes(),
            grib.len() as u64,
            model == Model::Gfs,
        )
        .unwrap();
        Self { plan, grib, idx }
    }

    fn read(&self, range: &CloudRange) -> Result<Vec<u8>, String> {
        Ok(self.grib[range.first as usize..=range.last as usize].to_vec())
    }

    fn decode(&self) -> DecodedHour {
        self.plan
            .decode_with(|r| self.read(r), fixture_values)
            .unwrap()
    }

    fn build(&self, hour: &DecodedHour) -> BuiltFrame {
        let catalogue_id = if self.plan.model == Model::Gfs { 1 } else { 2 };
        hour.build(catalogue_id, catalogue_id).unwrap()
    }
}

// J2a's template-written fixtures encode the constant in Section 5. Here the
// total also carries one one-bit residual to witness scan order and regridding.
fn message(plan: &Plan, range: &CloudRange) -> Vec<u8> {
    let source = include_bytes!("../snowpack_inputs/fixtures/f001.grib2");
    let mut id = source[16..37].to_vec();
    write_date(&mut id[12..19], plan.cycle);
    let mut grid = source[37..109].to_vec();
    let (nx, ny) = plan.model.native_shape();
    let points = nx * ny;
    let sentinel = match plan.model {
        Model::Gfs => grid::gfs_index(361, 0),
        // Native index independently calculated for output (row 333, col 1000).
        Model::Hrrr => 586 * grid::HRRR_NX + 970,
    };
    if plan.model == Model::Hrrr {
        grid = section(3, 81);
        put32(&mut grid, 6, points as u32);
        grid[13] = 30;
        grid[14] = 6;
        put32(&mut grid, 30, nx as u32);
        put32(&mut grid, 34, ny as u32);
        put32(&mut grid, 38, grid::HRRR_FIRST_LAT);
        put32(&mut grid, 42, grid::HRRR_FIRST_LON);
        grid[46] = 8;
        put32(&mut grid, 47, grid::HRRR_LAD);
        put32(&mut grid, 51, grid::HRRR_LOV);
        put32(&mut grid, 55, grid::HRRR_STEP_MM as u32);
        put32(&mut grid, 59, grid::HRRR_STEP_MM as u32);
        grid[64] = 64;
        put32(&mut grid, 65, grid::HRRR_LAD);
        put32(&mut grid, 69, grid::HRRR_LAD);
    }
    let spec = range.spec;
    let mut product = section(4, if spec.average { 58 } else { 34 });
    product[9..12].copy_from_slice(&[spec.category, spec.number, 2]);
    product[17] = 1;
    put32(&mut product, 18, u32::from(range.start_hour));
    product[22] = spec.surface;
    product[28..34].fill(255);
    if let Field::PressureCover(mb) = range.field {
        put32(&mut product, 24, u32::from(mb) * 100);
    }
    if spec.average {
        product[8] = 8;
        let valid = crate::snowpack::h0_text(plan.valid_unix / 3600)
            .parse()
            .unwrap();
        write_date(&mut product[34..41], valid);
        product[41] = 1;
        product[47] = 2;
        product[48] = 1;
        put32(&mut product, 49, u32::from(plan.lead - range.start_hour));
        product[53] = 255;
    }
    let reference: f32 = match range.field {
        Field::Total => 83.0,
        Field::Low => 26.0,
        Field::Mid => 32.0,
        Field::High => 43.0,
        Field::LowBase => 100_000.0,
        Field::LowTop => 75_000.0,
        Field::MidBase => 77_500.0,
        Field::MidTop => 55_000.0,
        Field::HighBase => 45_000.0,
        Field::HighTop => 25_000.0,
        Field::Base => 650.0,
        Field::Top => 7410.0,
        Field::Ceiling => 1500.0,
        Field::EchoTop => 1800.0,
        Field::PressureCover(_) => 25.0,
    };
    let mut packing = section(5, 21);
    put32(&mut packing, 5, points as u32);
    put32(&mut packing, 11, reference.to_bits());
    let mut bitmap = section(6, 6);
    bitmap[5] = 255;
    let mut data = section(7, 5);
    if range.field == Field::Total {
        packing[19] = 1;
        data = section(7, 5 + points.div_ceil(8));
        data[5 + sentinel / 8] = 1 << (7 - sentinel % 8);
    }
    let mut body = b"GRIB\0\0\0\x02\0\0\0\0\0\0\0\0".to_vec();
    for part in [id, grid, product, packing, bitmap, data] {
        body.extend(part);
    }
    body.extend(b"7777");
    let len = body.len() as u64;
    body[8..16].copy_from_slice(&len.to_be_bytes());
    body
}

fn section(number: u8, len: usize) -> Vec<u8> {
    let mut bytes = vec![0; len];
    put32(&mut bytes, 0, len as u32);
    bytes[4] = number;
    bytes
}

fn write_date(out: &mut [u8], stamp: u32) {
    out[..2].copy_from_slice(&((stamp / 1_000_000) as u16).to_be_bytes());
    for (index, shift) in [10_000, 100, 1].into_iter().enumerate() {
        out[2 + index] = (stamp / shift % 100) as u8;
    }
}

fn put32(out: &mut [u8], offset: usize, value: u32) {
    out[offset..offset + 4].copy_from_slice(&value.to_be_bytes());
}

fn fixture_values(grib: GribMessage<'_>, points: usize) -> Result<(Vec<f64>, f64), String> {
    let packing = grib.section(5);
    let reference = f32::from_bits(grib::be32(packing, 11)) as f64;
    assert_eq!(grib::be16(packing, 9), 0);
    assert_eq!(grib::be32(packing, 5) as usize, points);
    let data = &grib.section(7)[5..];
    let mut result = vec![reference; points];
    if packing[19] == 1 {
        for (i, value) in result.iter_mut().enumerate() {
            *value += f64::from(data[i / 8] >> (7 - i % 8) & 1);
        }
    }
    Ok((result, 0.0))
}

fn pixel(frame: &Frame<ModPixel>, row: usize, col: usize) -> ModPixel {
    let columns = usize::from(frame.header.grid.nx).div_ceil(BLOCK_PX);
    frame.tiles[row / BLOCK_PX * columns + col / BLOCK_PX].pixels
        [row % BLOCK_PX * BLOCK_PX + col % BLOCK_PX]
}

fn check_frame(fixtures: &Fixtures, hour: &DecodedHour) {
    let built = fixtures.build(hour);
    let frame = built.frame;
    assert_eq!(built.failure_counts.bad_points, 0);
    assert_eq!(built.failure_counts.no_top_points, 0);
    assert_eq!(frame.inputs[0].sha256, hour.source_sha256());
    assert_eq!(
        frame.header.run_init_unix,
        1_796_083_200 + u32::from(fixtures.plan.model == Model::Hrrr) * 7200
    );
    assert_eq!(frame.header.bucket * 3600, 1_796_094_000);
    let golden = match fixtures.plan.model {
        Model::Gfs => {
            assert_eq!(frame.header.grid, GLOBAL_GRID);
            assert_eq!(hour.plane(Field::PressureCover(700)).unwrap()[0], 63);
            assert_eq!(
                pixel(&frame, 361, 0),
                ModPixel {
                    low: 65,
                    mid: 80,
                    high: 108,
                    tot: 210,
                    top: 104,
                    cv: 0
                }
            );
            assert_eq!(pixel(&frame, 361, 1).tot, 208);
            GFS_GOLDEN
        }
        Model::Hrrr => {
            assert_eq!(frame.header.grid, CONUS_GRID);
            assert_eq!(hour.plane(Field::Ceiling).unwrap()[0], 1500);
            assert_eq!(hour.plane(Field::EchoTop).unwrap()[0], 1800);
            assert_eq!(
                pixel(&frame, 333, 1000),
                ModPixel {
                    low: 65,
                    mid: 80,
                    high: 108,
                    tot: 210,
                    top: 74,
                    cv: 0
                }
            );
            assert_eq!(pixel(&frame, 334, 1000).tot, 208);
            assert_eq!(pixel(&frame, 900, 2000), ModPixel::NO_COVERAGE);
            HRRR_GOLDEN
        }
    };
    let encoded = frame.encode().unwrap();
    let digest = format!("{:x}", Sha256::digest(&encoded.bytes));
    assert_eq!(digest, golden);
    let decoded = Frame::decode(&encoded.bytes, &encoded.head_sha256).unwrap();
    assert!(frame == decoded);
}

#[test]
fn gfs_synthetic_mod1_golden() {
    let f = Fixtures::new(Model::Gfs);
    check_frame(&f, &f.decode());
}

#[test]
fn hrrr_synthetic_mod1_golden() {
    let f = Fixtures::new(Model::Hrrr);
    check_frame(&f, &f.decode());
}

#[test]
fn pressure_table_and_layer_boundaries() {
    for (pressure, height) in [
        (101325, 0),
        (100000, 111),
        (80000, 1949),
        (50000, 5574),
        (22632, 11000),
        (5475, 20000),
    ] {
        assert!(pressure_height_metres(pressure).unwrap().abs_diff(height) <= 2);
    }
    assert_eq!(pressure_height_metres(0), None);
    assert_eq!(pressure_height_metres(110001), None);
    assert_eq!([1999, 2000, 6000, 6001].map(band), [0, 1, 1, 2]);
    assert_eq!(
        gfs_layers([80, 0, 0], [100000, 70000, 0, 0, 0, 0])
            .unwrap()
            .layers,
        [80, 80, 0]
    );
    // A cloudy deck without pressures stays in its own band and hides the top
    // when it is the highest cloudy deck; one under a deck with geometry does not.
    let column = |layers, top, no_geometry| {
        Some(Column {
            layers,
            top,
            no_geometry,
        })
    };
    assert_eq!(
        gfs_layers([80, 0, 30], [MISSING_SAMPLE, 70000, 0, 0, 30000, 20000]),
        column([80, 0, 30], pressure_height_metres(20000), true)
    );
    assert_eq!(
        gfs_layers([80, 30, 0], [100000, 70000, 50000, MISSING_SAMPLE, 0, 0]),
        column([80, 80, 0], None, true)
    );
    assert_eq!(
        gfs_layers([0, 30, 0], [MISSING_SAMPLE, 0, INVALID_SAMPLE, 30000, 0, 0]),
        None
    );
    assert_eq!(gfs_layers([80, 0, 0], [70000, 100000, 0, 0, 0, 0]), None);
    assert_eq!(
        hrrr_layers([60, 20, 40], [6001, 8000]).unwrap().layers,
        [0, 0, 60]
    );
    assert_eq!(
        hrrr_layers([60, 20, 40], [MISSING_SAMPLE, 8000]),
        Some(Column {
            layers: [60, 20, 40],
            top: None,
            no_geometry: true
        })
    );
}

#[test]
fn hostile_ranges_and_grid_shapes() {
    let fixtures = Fixtures::new(Model::Gfs);
    let error = |result: Result<DecodedHour, String>| result.err().unwrap();
    assert!(error(fixtures.plan.decode_with(
        |range| {
            let mut body = fixtures.read(range)?;
            body.pop();
            Ok(body)
        },
        fixture_values
    ))
    .contains("wrong number of range bytes"));
    assert!(error(fixtures.plan.decode_with(
        |range| {
            let mut body = fixtures.read(range)?;
            body[37 + 34] ^= 1;
            Ok(body)
        },
        fixture_values
    ))
    .contains("grid shape"));
    assert!(error(fixtures.plan.decode_with(
        |range| fixtures.read(range),
        |_, points| { Ok((vec![0.0; points - 1], 0.0)) }
    ))
    .contains("wrong length"));
    assert!(error(fixtures.plan.decode_with(
        |range| {
            let mut bytes = fixtures.read(range)?;
            bytes[28..30].fill(255);
            Ok(bytes)
        },
        fixture_values
    ))
    .contains("run time"));
    assert!(error(fixtures.plan.decode_with(
        |range| fixtures.read(range),
        |_, points| { Ok((vec![0.0; points], f64::NAN)) }
    ))
    .contains("packing error"));
}

#[test]
fn forecast_grib_reference_and_process_codes() {
    for model in [Model::Gfs, Model::Hrrr] {
        let f = Fixtures::new(model);
        let range = &f.plan.ranges()[0];
        let body = f.read(range).unwrap();
        let grid_len = GribMessage::parse(&body).unwrap().section(3).len();
        for offset in [16 + 11, 16 + 20, 37 + grid_len + 11] {
            let mut bad = body.clone();
            bad[offset] = 0;
            let error =
                grib::validate(&f.plan, range, GribMessage::parse(&bad).unwrap()).unwrap_err();
            assert!(error.contains("reference time significance, data type or generating process"));
        }
    }
}

#[test]
fn hrrr_zero_lead_grib_analysis_codes() {
    let f = Fixtures::new(Model::Hrrr);
    let idx = f.idx.replace("1 hour fcst", "anl");
    let plan = plan(
        Model::Hrrr,
        HRRR_CYCLE,
        0,
        idx.as_bytes(),
        f.grib.len() as u64,
        false,
    )
    .unwrap();
    let range = &plan.ranges()[0];
    let mut body = message(&plan, range);
    grib::validate(&plan, range, GribMessage::parse(&body).unwrap()).unwrap();
    body[16 + 11] = 0;
    body[16 + 20] = 0;
    body[37 + 81 + 11] = 0;
    grib::validate(&plan, range, GribMessage::parse(&body).unwrap()).unwrap();
    body[16 + 20] = 1;
    assert!(grib::validate(&plan, range, GribMessage::parse(&body).unwrap()).is_err());
}

#[test]
fn one_permille_budget_counts_distinct_bad_points() {
    let fixtures = Fixtures::new(Model::Hrrr);
    let decode = |count| {
        fixtures
            .plan
            .decode_with(
                |r| fixtures.read(r),
                |message, points| {
                    let (mut values, error) = fixture_values(message, points)?;
                    if message.section(4)[9..11] == [6, 1] {
                        values[..count].fill(f64::NAN);
                    }
                    if message.section(4)[9..11] == [6, 3] {
                        values[0] = f64::INFINITY;
                    }
                    Ok((values, error))
                },
            )
            .unwrap()
    };
    let (nx, ny) = Model::Hrrr.native_shape();
    let limit = nx * ny * MAX_BAD_PERMILLE / 1000;
    let hour = decode(limit);
    assert_eq!(hour.plane(Field::Total).unwrap()[0], MISSING_SAMPLE);
    assert_eq!(hour.plane(Field::Low).unwrap()[0], INVALID_SAMPLE);
    let (pixels, counts) = hour.native_pixels().unwrap();
    assert_eq!(pixels[0], ModPixel::NO_COVERAGE);
    assert_eq!(
        counts,
        FailureCounts {
            native_points: nx * ny,
            bad_points: limit,
            no_top_points: 0,
            no_geometry_points: 0,
        }
    );
    assert!(decode(limit + 1)
        .native_pixels()
        .err()
        .unwrap()
        .contains("above 1 permille"));
}

#[test]
fn gfs_poles_count_once_toward_budget() {
    let mut hour = Fixtures::new(Model::Gfs).decode();
    let (nx, ny) = Model::Gfs.native_shape();
    let unique_points = 1_035_362;
    let limit = unique_points * MAX_BAD_PERMILLE / 1000;
    let total = hour.planes.get_mut(&Field::Total).unwrap();
    total[..nx].fill(INVALID_SAMPLE);
    total[nx * (ny - 1)..].fill(INVALID_SAMPLE);
    total[nx..nx + limit - 2].fill(INVALID_SAMPLE);
    let (_, counts) = hour.native_pixels().unwrap();
    assert_eq!(counts.native_points, unique_points);
    assert_eq!(counts.bad_points, limit);

    hour.planes.get_mut(&Field::Total).unwrap()[nx + limit - 2] = INVALID_SAMPLE;
    assert!(hour.native_pixels().err().unwrap().contains("1036/1035362"));
}

#[test]
fn gfs_cloudy_column_without_decks_and_unused_pressures() {
    let mut hour = Fixtures::new(Model::Gfs).decode();
    let i = grid::GFS_NX;
    for field in [Field::Low, Field::Mid, Field::High] {
        let covers = hour.planes.get_mut(&field).unwrap();
        covers[i] = 0;
        covers[i + 3] = 0;
    }
    hour.planes.get_mut(&Field::Total).unwrap()[i + 3] = 0;
    hour.planes.get_mut(&Field::Low).unwrap()[i + 1] = 0;
    let invalid = grib::quantize(Unit::Pascals, vec![120_000.0], 0.0).unwrap()[0];
    assert_eq!(invalid, INVALID_SAMPLE);
    hour.planes.get_mut(&Field::LowTop).unwrap()[i..i + 4].fill(invalid);

    let (pixels, counts) = hour.native_pixels().unwrap();
    assert_eq!(counts.no_top_points, 1);
    assert_eq!(counts.bad_points, 1);
    assert_eq!(pixels[i].to_planes(), [0, 0, 0, 208, 255, 0]);
    assert_eq!(pixels[i + 1].to_planes(), [0, 80, 108, 208, 104, 0]);
    assert_eq!(pixels[i + 2], ModPixel::NO_COVERAGE);
    assert_eq!(pixels[i + 3].to_planes(), [0, 0, 0, 0, 255, 0]);
}

#[test]
fn gfs_cloudy_deck_without_pressures_keeps_nominal_band() {
    let mut hour = Fixtures::new(Model::Gfs).decode();
    let (_, before) = hour.native_pixels().unwrap();
    let i = grid::GFS_NX;
    let mut set = |field, at: usize, value| hour.planes.get_mut(&field).unwrap()[at] = value;
    // i: a cloudy low deck with geometry under a mid deck without a base.
    // i + 1: a low deck without a top under a high deck with geometry.
    for (at, covers) in [(i, [40, 120, 0]), (i + 1, [90, 0, 30])] {
        set(Field::Total, at, 200);
        for (field, cover) in [Field::Low, Field::Mid, Field::High]
            .into_iter()
            .zip(covers)
        {
            set(field, at, cover);
        }
    }
    set(Field::MidBase, i, MISSING_SAMPLE);
    set(Field::LowTop, i + 1, MISSING_SAMPLE);
    // An unused deck's pressures stay unchecked; an inverted deck is invalid.
    set(Field::HighBase, i, INVALID_SAMPLE);
    let (pixels, counts) = hour.native_pixels().unwrap();
    assert_eq!(counts.bad_points, before.bad_points);
    assert_eq!(counts.no_geometry_points, before.no_geometry_points + 2);
    let p = &hour.planes;
    let height = |field: Field, at: usize| pressure_height_metres(p[&field][at]).unwrap();
    let low_band =
        |at| super::band(height(Field::LowBase, at))..=super::band(height(Field::LowTop, at));
    // The mid deck lacks geometry and is the highest cloudy deck: no top.
    assert_eq!(pixels[i].top, quantize_top(None));
    assert!(pixels[i].mid >= 120);
    for band in low_band(i) {
        assert!([pixels[i].low, pixels[i].mid, pixels[i].high][band] >= 40);
    }
    // The highest cloudy deck has geometry: its top is the column top.
    assert_eq!(
        pixels[i + 1].top,
        quantize_top(Some(height(Field::HighTop, i + 1)))
    );
    assert_eq!(pixels[i + 1].low, 90);
    let base = height(Field::HighBase, i + 1);
    assert!(super::band(base) <= 2 && pixels[i + 1].high >= 30);
    hour.planes.get_mut(&Field::HighBase).unwrap()[i + 1] = 2_000;
    let (pixels, counts) = hour.native_pixels().unwrap();
    assert_eq!(pixels[i + 1], ModPixel::NO_COVERAGE);
    assert_eq!(counts.bad_points, before.bad_points + 1);
}

#[test]
fn hrrr_clear_sky_grib_height_sentinels() {
    let f = Fixtures::new(Model::Hrrr);
    let hour = f
        .plan
        .decode_with(
            |range| {
                let mut body = f.read(range)?;
                let reference: f32 = match range.field {
                    Field::Base => -5000.0,
                    Field::Top => -6000.0,
                    _ => 0.0,
                };
                let packing = 37 + 81 + 34;
                put32(&mut body, packing + 11, reference.to_bits());
                if range.field == Field::Total {
                    let data_end = body.len() - 4;
                    body[packing + 21 + 6 + 5..data_end].fill(0);
                }
                Ok(body)
            },
            fixture_values,
        )
        .unwrap();
    for field in [Field::Base, Field::Top] {
        assert_eq!(hour.plane(field).unwrap()[0], MISSING_SAMPLE);
    }
    let (pixels, counts) = hour.native_pixels().unwrap();
    assert_eq!(counts.bad_points, 0);
    assert_eq!(counts.no_top_points, 0);
    assert_eq!(pixels[0].to_planes(), [0, 0, 0, 0, 255, 0]);
}

#[test]
fn hrrr_cloudy_missing_geometry_and_unused_diagnostics() {
    let f = Fixtures::new(Model::Hrrr);
    let hour = f
        .plan
        .decode_with(
            |range| f.read(range),
            |message, points| {
                let (mut values, error) = fixture_values(message, points)?;
                let product = message.section(4);
                match (product[9], product[10], product[22]) {
                    (6, 1, 10) => values[5] = 0.0,
                    (6, 3..=5, _) => values[2] = 0.0,
                    (3, 5, 2) => values[..6].copy_from_slice(&[
                        f64::NAN,
                        650.0,
                        -5000.0,
                        -5000.0,
                        -2000.0,
                        60_000.0,
                    ]),
                    (3, 5, 3) => values[1] = f64::NAN,
                    (3, 5, 215) | (16, 3, 3) => values.fill(60_000.0),
                    _ => (),
                }
                Ok((values, error))
            },
        )
        .unwrap();

    assert_eq!(hour.plane(Field::Base).unwrap()[2], MISSING_SAMPLE);
    assert_eq!(hour.plane(Field::Base).unwrap()[3], INVALID_SAMPLE);
    assert_eq!(hour.plane(Field::Ceiling).unwrap()[0], INVALID_SAMPLE);
    assert_eq!(hour.plane(Field::EchoTop).unwrap()[0], INVALID_SAMPLE);
    let (pixels, counts) = hour.native_pixels().unwrap();
    assert_eq!(counts.no_top_points, 3);
    assert_eq!(counts.no_geometry_points, 3);
    assert_eq!(counts.bad_points, 2);
    assert_eq!(pixels[0].to_planes(), [65, 80, 108, 208, 255, 0]);
    assert_eq!(pixels[1], pixels[0]);
    assert_eq!(pixels[2].to_planes(), [0, 0, 0, 208, 255, 0]);
    assert_eq!(pixels[3..5], [ModPixel::NO_COVERAGE; 2]);
    assert_eq!(pixels[5].to_planes(), [65, 80, 108, 0, 255, 0]);
    assert_eq!(pixels[6].to_planes(), [65, 80, 108, 208, 74, 0]);
}

#[test]
fn source_digest_covers_inventory_length_and_selected_bytes_in_object_order() {
    let f = Fixtures::new(Model::Gfs);
    let object_len = f.grib.len() as u64;
    let make_plan =
        |idx: &str, len| plan(Model::Gfs, GFS_CYCLE, 3, idx.as_bytes(), len, false).unwrap();
    let plan = make_plan(&f.idx, object_len);
    let mut expected = b"cloudmodel-source-v1\0".to_vec();
    expected.extend_from_slice(&(f.idx.len() as u64).to_le_bytes());
    expected.extend_from_slice(f.idx.as_bytes());
    expected.extend_from_slice(&object_len.to_le_bytes());
    let mut last_end = None;
    for range in plan.ranges() {
        assert!(last_end.is_none_or(|end| range.first > end));
        last_end = Some(range.last);
        expected.extend_from_slice(&range.first.to_le_bytes());
        expected.extend_from_slice(&range.last.to_le_bytes());
        expected.extend_from_slice(&f.read(range).unwrap());
    }
    let original = plan.decode_with(|r| f.read(r), fixture_values).unwrap();
    let digest: [u8; 32] = Sha256::digest(expected).into();
    assert_eq!(original.source_sha256(), digest);

    // The last record is unselected, so these variations preserve the fetched bytes.
    for changed in [
        make_plan(f.idx.trim_end(), object_len),
        make_plan(&f.idx, object_len + 1),
    ] {
        let decoded = changed.decode_with(|r| f.read(r), fixture_values).unwrap();
        assert_ne!(decoded.source_sha256(), digest);
    }
    let changed = plan
        .decode_with(
            |r| {
                let mut bytes = f.read(r)?;
                if r.field == Field::Total {
                    // An allowed generating process ID change with unchanged decoded values.
                    bytes[37 + 72 + 13] ^= 1;
                }
                Ok(bytes)
            },
            fixture_values,
        )
        .unwrap();
    assert_eq!(changed.plane(Field::Total), original.plane(Field::Total));
    assert_ne!(changed.source_sha256(), digest);
}

// Encode each selected native index as a little-endian u32 in output row-major
// order. u32::MAX marks cells outside the source footprint.
fn lookup_digest(
    grid: wxsky_frames::Grid,
    index: impl Fn(usize, usize) -> Option<usize>,
) -> String {
    let mut digest = Sha256::new();
    for row in 0..usize::from(grid.ny) {
        for col in 0..usize::from(grid.nx) {
            digest.update(index(row, col).map_or(u32::MAX, |i| i as u32).to_le_bytes());
        }
    }
    format!("{:x}", digest.finalize())
}

#[test]
fn gfs_global_lookup_digest() {
    assert_eq!(
        lookup_digest(GLOBAL_GRID, |r, c| Some(grid::gfs_index(r, c))),
        "37cd97715cabe5c2cc409e9c787536472883955705aa6c2cc8c06e8f808be3e4"
    );
}

#[test]
fn hrrr_lambert_lookup_digest() {
    let lookup = grid::LambertLookup::new();
    assert_eq!(
        lookup_digest(CONUS_GRID, |r, c| lookup.index(r, c)),
        "da91c8535bdfa96104751d5060a216860621544215148da044ec9c47e158caaf"
    );
}

#[test]
fn planner_distinguishes_snapshots_and_averages() {
    let fixtures = Fixtures::new(Model::Gfs);
    assert_eq!(fixtures.plan.ranges().len(), 11);
    assert_eq!(fixtures.plan.ranges()[0].field, Field::Total);
    assert_eq!(fixtures.plan.ranges()[0].start_hour, 3);
    let read_plan = |idx: &str| {
        plan(
            Model::Gfs,
            GFS_CYCLE,
            3,
            idx.as_bytes(),
            fixtures.grib.len() as u64,
            false,
        )
    };
    let without_levels = read_plan(&fixtures.idx).unwrap();
    assert_eq!(without_levels.ranges().len(), 10);
    let duplicate = fixtures.idx.replacen("0-3 hour ave fcst", "3 hour fcst", 1);
    assert!(read_plan(&duplicate).err().unwrap().contains("duplicate"));
    let missing = fixtures
        .idx
        .replace("PRES:low cloud top level", "TMP:low cloud top level");
    assert!(read_plan(&missing)
        .err()
        .unwrap()
        .contains("no PRES low cloud top level"));
}

#[test]
#[ignore = "requires the local S-A1 provider inventory and total-cloud probe files"]
fn local_inventory_probe() {
    let root = std::env::var_os("WXMOD_PROBE_ROOT").unwrap();
    let root = Path::new(&root);
    for (model, cycle, lead, idx, grib, expected_count, first, last) in [
        (
            Model::Gfs,
            GFS_CYCLE,
            3,
            "gfs_f003.idx",
            "gfs/tcdc_f003.grib2",
            32,
            441_423_759,
            442_256_421,
        ),
        (
            Model::Hrrr,
            HRRR_CYCLE,
            1,
            "hrrr.idx",
            "hrrr/tcdc.grib2",
            8,
            83_477_047,
            84_259_197,
        ),
    ] {
        let idx = fs::read(root.join(idx)).unwrap();
        // EOF is immaterial for these selections because none is the last record.
        let provisional_len = 600_000_000;
        let plan = plan(
            model,
            cycle,
            lead,
            &idx,
            provisional_len,
            model == Model::Gfs,
        )
        .unwrap();
        assert_eq!(plan.ranges().len(), expected_count);
        for r in plan.ranges() {
            println!(
                "{model:?} {} {} f{lead:03} start={} bytes={}-{}",
                r.parameter, r.level, r.start_hour, r.first, r.last
            );
        }
        let total = plan
            .ranges()
            .iter()
            .find(|r| r.field == Field::Total)
            .unwrap();
        assert_eq!((total.first, total.last), (first, last));
        let body = fs::read(root.join(grib)).unwrap();
        assert_eq!(body.len() as u64, last - first + 1);
        let message = GribMessage::parse(&body).unwrap();
        grib::validate(&plan, total, message).unwrap();
        assert_eq!(grib::be16(message.section(5), 9), 3);
    }
}

#[cfg(target_arch = "x86_64")]
#[test]
#[ignore = "requires a pinned ecCodes installation and clean loader environment"]
fn pinned_synthetic_mod1() {
    let decoder = crate::snowpack_inputs::fixture_decoder().0;
    for model in [Model::Gfs, Model::Hrrr] {
        let fixtures = Fixtures::new(model);
        let hour = fixtures
            .plan
            .decode(&decoder, |r| fixtures.read(r))
            .unwrap();
        check_frame(&fixtures, &hour);
    }
    decoder.verify_after().unwrap();
}

#[cfg(target_arch = "x86_64")]
#[test]
#[ignore = "requires pinned ecCodes and saved complete GFS/HRRR GRIB objects with their inventories"]
fn real_object_roundtrip() {
    let decoder = crate::snowpack_inputs::fixture_decoder().0;
    // WXMOD_MODEL=GFS or HRRR runs one model alone; unset runs both.
    let only = std::env::var("WXMOD_MODEL").ok();
    for (model, prefix, domain) in [(Model::Gfs, "WXMOD_GFS", 1), (Model::Hrrr, "WXMOD_HRRR", 2)] {
        if only.as_deref().is_some_and(|name| name != model.name()) {
            continue;
        }
        let env = |suffix| std::env::var(format!("{prefix}_{suffix}")).unwrap();
        let idx = fs::read(env("IDX")).unwrap();
        let mut object = File::open(env("GRIB")).unwrap();
        let object_len = object.metadata().unwrap().len();
        let cycle = env("CYCLE").parse().unwrap();
        let lead = env("LEAD").parse().unwrap();
        let plan = plan(model, cycle, lead, &idx, object_len, model == Model::Gfs).unwrap();
        let hour = plan
            .decode(&decoder, |r| {
                object
                    .seek(SeekFrom::Start(r.first))
                    .map_err(|e| e.to_string())?;
                let mut body = vec![0; (r.last - r.first + 1) as usize];
                object.read_exact(&mut body).map_err(|e| e.to_string())?;
                Ok(body)
            })
            .unwrap();
        let built = hour.build(domain, domain).unwrap();
        let encoded = built.frame.encode().unwrap();
        let decoded = Frame::<ModPixel>::decode(&encoded.bytes, &encoded.head_sha256).unwrap();
        assert!(decoded == built.frame);
        let replay = hour.build(domain, domain).unwrap().frame.encode().unwrap();
        assert_eq!(encoded.bytes, replay.bytes);
        let (pixels, counts) = hour.native_pixels().unwrap();
        assert_eq!(counts, built.failure_counts);
        // Total cover in percent over native pixels; GFS pole rows count per copy.
        let edges = [1, 10, 25, 50, 75, 90, 99];
        let mut histogram = [0usize; 9];
        let mut cloudy = 0;
        for pixel in pixels.iter().filter(|p| **p != ModPixel::NO_COVERAGE) {
            let percent = u32::from(pixel.tot) * 2 / 5;
            cloudy += usize::from(pixel.tot > 0);
            histogram[match pixel.tot {
                0 => 0,
                _ => 1 + edges.iter().filter(|&&e| percent >= e).count(),
            }] += 1;
        }
        println!(
            "{model:?} {cycle} f{lead:03} {:?} MOD1 {} B SHA-256 {:x}",
            built.failure_counts,
            encoded.bytes.len(),
            Sha256::digest(&encoded.bytes)
        );
        println!(
            "{model:?} total cover histogram [0, >0-1, 1-10, 10-25, 25-50, 50-75, 75-90, 90-99, 99-100] % {histogram:?}; \
             cloudy {cloudy}, no-top share {:.3}",
            built.failure_counts.no_top_points as f64 / cloudy as f64
        );
    }
    decoder.verify_after().unwrap();
}
