use super::*;

const CYCLE: u32 = 2026010100;
const IDX: &[u8] = include_bytes!("../fixtures/f001.idx");
const GRIB: &[u8] = include_bytes!("../fixtures/f001.grib2");

#[test]
fn inventory_selects_ordered_ranges_and_temporal_products() {
    for lead in 1..=MAX_LEAD {
        let first = lead - 1;
        let text = std::str::from_utf8(IDX)
            .unwrap()
            .replace(
                "0-1 hour ave fcst",
                &format!("{first}-{lead} hour ave fcst"),
            )
            .replace(":1 hour fcst", &format!(":{lead} hour fcst"));
        let ranges = gfs_ranges(CYCLE, lead, text.as_bytes(), GRIB.len() as u64).unwrap();
        assert_eq!(ranges.len(), FIELD_COUNT);
        assert_eq!(ranges.first().unwrap().start_hour, first);
        assert_eq!(ranges.last().unwrap().last, GRIB.len() as u64 - 1);
        assert!(ranges.windows(2).all(|p| p[0].last < p[1].first));
        assert_eq!(ranges.iter().filter(|r| r.parameter == "PRATE").count(), 1);
        assert!(gfs_url(CYCLE, lead)
            .unwrap()
            .ends_with(&format!("f{lead:03}")));
    }
    let analysis = std::str::from_utf8(IDX)
        .unwrap()
        .replace(":1 hour fcst", ":anl");
    assert!(gfs_ranges(CYCLE, 0, analysis.as_bytes(), GRIB.len() as u64).is_err());
    assert!(gfs_url(CYCLE, 0).is_err());
    assert!(gfs_ranges(CYCLE + 6, 1, IDX, GRIB.len() as u64).is_err());
    assert!(gfs_ranges(CYCLE, 2, IDX, GRIB.len() as u64).is_err());
    assert!(gfs_ranges(CYCLE, 1, IDX, 100).is_err());
    let text = std::str::from_utf8(IDX).unwrap().replace("2:203:", "2:0:");
    assert_ne!(text.as_bytes(), IDX);
    assert!(gfs_ranges(CYCLE, 1, text.as_bytes(), GRIB.len() as u64).is_err());
    assert!(gfs_url(2026023000, 1).is_err());
    assert!(gfs_url(CYCLE, MAX_LEAD + 1).is_err());
    println!(
        "GFS sample index {} B, GRIB2 object {} B",
        IDX.len(),
        GRIB.len()
    );
}

#[test]
fn source_selection_covers_archived_cycles_and_all_lookahead() {
    let h0 = snowpack::h0_parse("2026010100").unwrap();
    for (cycle, end) in [(2025123112, h0 - 6), (2025123118, h0)] {
        for lead in 1..=6 {
            assert_eq!(
                gfs_source_hour(h0, end - 6 + u32::from(lead)),
                Ok((cycle, lead))
            );
        }
    }
    for lead in 1..=MAX_LEAD {
        assert_eq!(gfs_source_hour(h0, h0 + u32::from(lead)), Ok((CYCLE, lead)));
    }
    assert_eq!(gfs_source_hour(h0, h0 - 240), Ok((2025122118, 6)));
    assert!(gfs_source_hour(h0, h0 - 241).is_err());
    assert!(gfs_source_hour(h0, h0 + 42).is_err());
    assert!(gfs_source_hour(h0 + 1, h0 + 1).is_err());
    assert!(gfs_source_hour(h0, 0).is_err());
}

fn fixture_hour(lead: u8, start: u8) -> GfsHour {
    let ranges = gfs_ranges(CYCLE, 1, IDX, GRIB.len() as u64).unwrap();
    let mut planes = std::array::from_fn(|_| None);
    for range in ranges {
        let message = &GRIB[range.first as usize..=range.last as usize];
        planes[range.field] = Some(fixture_plane(&range, message, lead, start));
    }
    GfsHour {
        cycle: CYCLE,
        lead,
        planes,
    }
}

// The synthetic fixture puts each reference in section 5 and adds +1 K to a
// single air-temperature pixel via JPEG2000. The transport tests can exercise
// the full Rust pipeline even when the pinned CI decoder is unavailable.
fn fixture_plane(range: &GfsRange, body: &[u8], lead: u8, start: u8) -> Plane {
    assert_eq!(&body[..4], b"GRIB");
    let mut offset = 16;
    while body[offset + 4] != 5 {
        offset += u32::from_be_bytes(body[offset..offset + 4].try_into().unwrap()) as usize;
    }
    let value = f32::from_be_bytes(body[offset + 11..offset + 15].try_into().unwrap()) as f64;
    let mut values = if range.field == Field::Land as usize {
        let mut mask = vec![0.0; NI * NJ];
        for i in [720, 721, NI + 720, NI + 721] {
            mask[i] = value;
        }
        mask
    } else {
        vec![value; NI * NJ]
    };
    if range.field == Field::Air as usize {
        values[NI + 721] += 1.0;
    }
    let start = if SPECS[range.field].average {
        start
    } else {
        lead
    };
    Plane {
        values,
        start,
        error: 0.0,
    }
}

const GOLDEN: Forcing = Forcing {
    z_cell: 102,
    fields: [
        -290, -615, MISSING, 360, MISSING, 50, 123, -215, 651, 125, 75, 18, 12, 46,
    ],
};

#[test]
fn reference_fixture_quantizes_once_and_checks_ranges() {
    let h = fixture_hour(1, 0);
    let grid = h.quantize(None).unwrap();
    // The UTC valid time is Jan 1, 01:00; the cell's supplied local date is Dec 31.
    let land = GfsCell {
        forcing: GOLDEN,
        is_sea: false,
    };
    assert_eq!(grid.cell(0, 0, 18, 12).unwrap(), Some(land));
    assert_eq!(
        h.quantize(None).unwrap().cell(0, 0, 18, 12).unwrap(),
        Some(land)
    );
    let coast = grid.cell(1, 0, 18, 12).unwrap().unwrap();
    assert!(!coast.is_sea);
    assert_eq!(coast.forcing.fields[snow::F_T2M], -265);
    let sea = grid.cell(10, 10, 0, 1).unwrap().unwrap();
    assert!(sea.is_sea);
    assert_eq!(sea.forcing.fields[snow::F_T2M], -315);
    assert_eq!(sea.forcing.fields[snow::F_HOUR], 0);
    assert_eq!(sea.forcing.fields[snow::F_MONTH], 1);
    assert_eq!(
        sea.forcing.fields[snow::F_PRECIP],
        GOLDEN.fields[snow::F_PRECIP]
    );
    assert_eq!(grid.failure_counts(), GfsFailureCounts::default());
    assert!(grid.cell(0, 0, 24, 1).is_err());
    assert!(grid.cell(0, 0, 0, 0).is_err());
    assert!(grid.cell(0, 0, 0, 13).is_err());
    assert!(grid.cell(1440, 0, 0, 1).is_err());
    assert_eq!(mean(-5, 2), -3);
    assert_eq!(mean(4, 3), 1);

    // The cells adjacent to the 0E longitude seam wrap between i=1439 and i=0.
    let mut points = vec![
        Point {
            land: Some(false),
            forcing: Some(GOLDEN)
        };
        POINTS
    ];
    for i in [0, NI - 1, NI, 2 * NI - 1] {
        points[i].forcing.as_mut().unwrap().z_cell = 102 + (i % 5) as i16;
    }
    let seam = GfsGrid::new(points)
        .unwrap()
        .cell(719, 0, 18, 12)
        .unwrap()
        .unwrap();
    assert!(seam.is_sea);
    assert_eq!(seam.forcing.z_cell, 104);
}

#[test]
fn invalid_points_are_local_and_counted() {
    let mut hour = fixture_hour(1, 0);
    hour.planes[Field::Cloud as usize].as_mut().unwrap().values[NI + 720] = 100.01;
    hour.planes[Field::Height as usize].as_mut().unwrap().values[NI + 724] = f64::INFINITY;
    hour.planes[Field::Land as usize].as_mut().unwrap().values[NI + 728] = f64::NAN;
    hour.planes[Field::Freezing as usize]
        .as_mut()
        .unwrap()
        .values[NI + 732] = f64::NAN;
    let grid = hour.quantize(None).unwrap();
    assert_eq!(
        grid.failure_counts(),
        GfsFailureCounts {
            bad_points: 2,
            bad_cells: 8,
            bad_sea_points: 1,
            bad_sea_cells: 4,
            sea_snod_zero_points: 0,
        }
    );
    for ci in [0, 4, 8] {
        assert_eq!(grid.cell(ci, 0, 0, 1).unwrap(), None);
    }
    assert!(grid.cell(1, 0, 0, 1).unwrap().is_some());
    assert!(grid.cell(12, 0, 0, 1).unwrap().is_some());

    // A corrupt sea reading is ignored in a coastal cell with valid land corners.
    hour.planes[Field::Cloud as usize].as_mut().unwrap().values[NI + 722] = f64::NAN;
    let grid = hour.quantize(None).unwrap();
    assert_eq!(
        grid.failure_counts(),
        GfsFailureCounts {
            bad_points: 2,
            bad_cells: 8,
            bad_sea_points: 2,
            bad_sea_cells: 6,
            sea_snod_zero_points: 0,
        }
    );
    assert!(!grid.cell(1, 0, 0, 1).unwrap().unwrap().is_sea);
    assert!(grid.cell(2, 0, 0, 1).unwrap().is_none());
}

#[test]
fn land_point_and_cell_limits_are_enforced() {
    let land = Point {
        land: Some(true),
        forcing: Some(GOLDEN),
    };
    let bad_land = Point {
        forcing: None,
        ..land
    };
    let cell_limit = CELLS * MAX_BAD_PERMILLE / 1000;
    let mut points = vec![land; POINTS];
    for i in 0..cell_limit / 4 {
        points[NI + 2 * i] = bad_land;
    }
    let mut grid = GfsGrid::new(points).unwrap();
    assert_eq!(grid.failure_counts().bad_cells, cell_limit / 4 * 4);
    grid.points[NI + 2 * (cell_limit / 4)] = bad_land;
    let error = GfsGrid::new(grid.points).err().unwrap();
    assert!(error.contains(&format!("{}/{}", cell_limit / 4 * 4 + 4, CELLS)));

    let point_limit = UNIQUE_POINTS * MAX_BAD_PERMILLE / 1000;
    let mut points = vec![land; POINTS];
    points[NI..NI + point_limit + 1].fill(bad_land);
    let error = GfsGrid::new(points).err().unwrap();
    assert!(error.contains(&format!(
        "{}/{UNIQUE_POINTS} rejected points",
        point_limit + 1
    )));
}

#[test]
fn sea_only_failures_do_not_abort_an_hour() {
    let mut hour = fixture_hour(1, 0);
    hour.planes[Field::Land as usize]
        .as_mut()
        .unwrap()
        .values
        .fill(0.0);
    hour.planes[Field::Air as usize]
        .as_mut()
        .unwrap()
        .values
        .fill(f64::NAN);
    let grid = hour.quantize(None).unwrap();
    assert_eq!(
        grid.failure_counts(),
        GfsFailureCounts {
            bad_points: 0,
            bad_cells: 0,
            bad_sea_points: UNIQUE_POINTS,
            bad_sea_cells: CELLS,
            sea_snod_zero_points: 0,
        }
    );
    assert!(grid.cell(0, 0, 0, 1).unwrap().is_none());
    assert!(grid.cell(10, 10, 0, 1).unwrap().is_none());
}

#[test]
fn bitmap_missing_sea_snow_depth_reads_as_zero() {
    let mut hour = fixture_hour(1, 0);
    let (sea, land) = (NI + 730, NI + 720);
    let depth = hour.planes[Field::Depth as usize].as_mut().unwrap();
    depth.values[sea] = f64::NAN;
    let grid = hour.quantize(None).unwrap();
    assert_eq!(grid.points[sea].land, Some(false));
    let filled = grid.points[sea].forcing.unwrap();
    assert_eq!(filled.fields[snow::F_DEPTH], 0);
    assert_ne!(GOLDEN.fields[snow::F_DEPTH], 0);
    assert_eq!(
        grid.failure_counts(),
        GfsFailureCounts {
            sea_snod_zero_points: 1,
            ..GfsFailureCounts::default()
        }
    );
    // The all-sea cells around the filled point stay valid and average its 0 mm.
    for ci in [9, 10] {
        let cell = grid.cell(ci, 0, 0, 1).unwrap().unwrap();
        assert!(cell.is_sea);
        let depth = mean(3 * GOLDEN.fields[snow::F_DEPTH], 4);
        assert_eq!(cell.forcing.fields[snow::F_DEPTH], depth);
    }
    // The land cell is unchanged.
    assert_eq!(grid.cell(0, 0, 18, 12).unwrap().unwrap().forcing, GOLDEN);

    // A missing land depth stays a budgeted failure, and the pole rows count once each.
    let depth = hour.planes[Field::Depth as usize].as_mut().unwrap();
    depth.values[land] = f64::NAN;
    depth.values[..700].fill(f64::NAN);
    depth.values[POINTS - 3..].fill(f64::NAN);
    let grid = hour.quantize(None).unwrap();
    assert!(grid.points[land].forcing.is_none());
    assert_eq!(grid.points[0].forcing.unwrap().fields[snow::F_DEPTH], 0);
    let counts = grid.failure_counts();
    assert_eq!((counts.bad_points, counts.bad_cells), (1, 4));
    assert_eq!((counts.bad_sea_points, counts.sea_snod_zero_points), (0, 3));
    assert!(grid.cell(0, 0, 18, 12).unwrap().is_none());
}

#[test]
fn bad_poles_are_counted_once_per_row() {
    let land = Point {
        land: Some(true),
        forcing: Some(GOLDEN),
    };
    let sea = Point {
        land: Some(false),
        ..land
    };
    let mut points = vec![land; POINTS];
    points[..NI].fill(Point {
        forcing: None,
        ..land
    });
    points[NI + 720] = Point {
        land: None,
        forcing: None,
    };
    points[POINTS - 2 * NI..POINTS - NI].fill(sea);
    points[POINTS - NI..].fill(Point {
        forcing: None,
        ..sea
    });
    let grid = GfsGrid::new(points).unwrap();
    assert_eq!(
        grid.failure_counts(),
        GfsFailureCounts {
            bad_points: 2,
            bad_cells: 5,
            bad_sea_points: 1,
            bad_sea_cells: 1,
            sea_snod_zero_points: 0,
        }
    );
    for ci in [0, 1439] {
        assert!(grid.cell(ci, 0, 0, 1).unwrap().is_none());
        assert!(grid.cell(ci, 1, 0, 1).unwrap().is_none());
        assert!(grid.cell(ci, 719, 0, 1).unwrap().is_none());
    }
    assert!(grid.cell(10, 1, 0, 1).unwrap().is_some());
    assert!(grid.cell(10, 718, 0, 1).unwrap().is_some());
}

#[test]
fn bounded_fields_clamp_only_within_packing_error() {
    let mut hour = fixture_hour(1, 0);
    let high = NI + 720;
    let low = high + 1;
    for (field, bound, rejected) in [
        (Field::Land, 1.0, high + 2),
        (Field::Humidity, 100.0, high + 3),
        (Field::Cloud, 100.0, high + 4),
    ] {
        let plane = hour.planes[field as usize].as_mut().unwrap();
        plane.error = 0.01;
        plane.values[high] = bound + plane.error;
        plane.values[low] = -plane.error;
        plane.values[rejected] = bound + 2.0 * plane.error;
    }
    let grid = hour.quantize(None).unwrap();
    assert_eq!(grid.points[high].land, Some(true));
    assert_eq!(grid.points[low].land, Some(false));
    assert_eq!(grid.points[high + 2].land, None);
    for field in [snow::F_RH, snow::F_CLOUD] {
        assert_eq!(grid.points[high].forcing.unwrap().fields[field], 100);
        assert_eq!(grid.points[low].forcing.unwrap().fields[field], 0);
    }
    for offset in 2..=4 {
        assert!(grid.points[high + offset].forcing.is_none());
    }
}

#[test]
fn deaverages_before_quantizing() {
    let mut previous = fixture_hour(5, 0);
    let mut hour = fixture_hour(6, 0);
    previous.cycle = 2025123118;
    hour.cycle = previous.cycle;
    let i = 720;
    hour.planes[Field::Sun as usize].as_mut().unwrap().values[i] = 115.0;
    hour.planes[Field::Precip as usize].as_mut().unwrap().values[i] = 0.002;
    assert!(hour.quantize(None).is_err());
    let result = hour.quantize(Some(&previous)).unwrap();
    // 6 * 115 - 5 * 123.25 = 73.75 W/m² before quantization.
    assert_eq!(result.points[i].forcing.unwrap().fields[snow::F_SW], 74);
    let fields = result.cell(0, 0, 18, 12).unwrap().unwrap().forcing.fields;
    assert_eq!(fields[snow::F_SW], 111);
    assert_eq!(fields[snow::F_PRECIP], 900);
    drop(result);
    let before = previous.plane(Field::Sun).unwrap();
    let current = hour.planes[Field::Sun as usize].as_mut().unwrap();
    current.values[i] = 0.0;
    assert_eq!(hourly_mean((current, Some(before), 6), i, SUN_KERNEL), None);
    current.error = 0.25;
    current.values[i] = before.values[i] * 5.0 / 6.0 - 0.125;
    assert_eq!(
        hourly_mean((current, Some(before), 6), i, SUN_KERNEL),
        Some(0.0)
    );
    let grid = hour.quantize(Some(&previous)).unwrap();
    assert_eq!(grid.points[i].forcing.unwrap().fields[snow::F_SW], 0);
    assert_eq!(grid.failure_counts(), GfsFailureCounts::default());
    hour.planes[Field::Precip as usize] = None;
    assert!(hour.quantize(Some(&previous)).is_err());
}

#[cfg(feature = "snowpack-eccodes")]
struct FixtureTransport {
    ignore_range: bool,
    ranges: usize,
}

#[cfg(feature = "snowpack-eccodes")]
impl Transport for FixtureTransport {
    fn send(&mut self, req: &Request) -> Result<super::super::Response, String> {
        let mut response = super::super::Response {
            status: 200,
            content_length: None,
            content_range: None,
            etag: Some("\"abc-1\"".into()),
            body: Vec::new(),
        };
        if req.method == Method::Head {
            response.content_length = Some(GRIB.len() as u64);
        } else if req.url.ends_with(".idx") {
            response.body = IDX.to_vec();
        } else {
            self.ranges += 1;
            assert_eq!(req.if_match.as_deref(), Some("\"abc-1\""));
            let (first, last) = req.range.unwrap();
            response.body = GRIB[first as usize..=last as usize].to_vec();
            if !self.ignore_range {
                response.status = 206;
                response.content_range = Some((first, last, GRIB.len() as u64));
            }
        }
        Ok(response)
    }
}

#[cfg(feature = "snowpack-eccodes")]
#[test]
fn fetch_uses_conditional_ranges_and_records_frozen_inputs() {
    let mut transport = FixtureTransport {
        ignore_range: false,
        ranges: 0,
    };
    let mut log = Vec::new();
    let hour = fetch_hour(
        CYCLE,
        1,
        &mut transport,
        &mut |entry| log.push(entry),
        |r, body| Ok(fixture_plane(r, body, 1, 0)),
    )
    .unwrap();
    assert_eq!(
        hour.quantize(None)
            .unwrap()
            .cell(0, 0, 18, 12)
            .unwrap()
            .unwrap()
            .forcing,
        GOLDEN
    );
    assert_eq!(transport.ranges, FIELD_COUNT);
    assert_eq!(log.len(), FIELD_COUNT + 1);
    assert!(log[0].key.ends_with("f001.idx"));
    assert_eq!(log[0].bytes, IDX.len());
    assert!(log[1].key.ends_with(";etag=\"abc-1\""));
    println!(
        "selected GRIB range bodies {} B",
        log[1..].iter().map(|l| l.bytes).sum::<usize>()
    );
    transport.ignore_range = true;
    assert!(
        fetch_hour(CYCLE, 1, &mut transport, &mut |_| {}, |_, _| panic!(
            "wrong range decoded"
        ))
        .is_err()
    );
}

#[cfg(feature = "snowpack-eccodes")]
#[test]
#[ignore = "requires the pinned CI ecCodes library"]
fn eccodes_ci_decodes_jpeg2000_fixture() {
    use std::path::Path;

    let path = std::env::var_os("BNGE_TEST_ECCODES_LIB").expect("absolute ecCodes library path");
    let version = std::env::var("BNGE_TEST_ECCODES_API")
        .unwrap()
        .parse()
        .unwrap();
    let sha = std::env::var("BNGE_TEST_ECCODES_SHA256").expect("pinned library SHA-256 in hex");
    assert_eq!(sha.len(), 64);
    assert!(sha.bytes().all(|b| b.is_ascii_hexdigit()));
    let sha = std::array::from_fn(|i| u8::from_str_radix(&sha[i * 2..i * 2 + 2], 16).unwrap());
    // Run the test binary directly in a clean loader environment. Cargo sets LD_LIBRARY_PATH.
    // Preset the exact definitions path so open need not mutate the environment.
    let definitions =
        std::env::var_os("ECCODES_DEFINITION_PATH").expect("absolute definitions path");
    let decoder =
        unsafe { Eccodes::open(Path::new(&path), version, sha, Path::new(&definitions)) }.unwrap();
    assert_eq!(decoder.library_sha256(), sha);
    let mut transport = FixtureTransport {
        ignore_range: false,
        ranges: 0,
    };
    let hour = fetch_gfs_hour(CYCLE, 1, &mut transport, &decoder, &mut |_| {}).unwrap();
    decoder.verify_after().unwrap();
    assert_eq!(decoder.source_hashes().library_sha256, sha);
    let grid = hour.quantize(None).unwrap();
    assert_eq!(grid.cell(0, 0, 18, 12).unwrap().unwrap().forcing, GOLDEN);
}

/// Serves one saved GFS object and its inventory, which may be a sparse copy
/// holding only the selected ranges.
#[cfg(feature = "snowpack-eccodes")]
struct SavedObject {
    idx: Vec<u8>,
    object: std::fs::File,
    len: u64,
}

#[cfg(feature = "snowpack-eccodes")]
impl Transport for SavedObject {
    fn send(&mut self, req: &Request) -> Result<super::super::Response, String> {
        use std::io::{Read, Seek, SeekFrom};

        let mut response = super::super::Response {
            status: 200,
            content_length: None,
            content_range: None,
            etag: Some("\"0123456789abcdef-1\"".into()),
            body: Vec::new(),
        };
        if req.method == Method::Head {
            response.content_length = Some(self.len);
        } else if req.url.ends_with(".idx") {
            response.body = self.idx.clone();
        } else {
            let (first, last) = req.range.unwrap();
            self.object
                .seek(SeekFrom::Start(first))
                .map_err(|e| e.to_string())?;
            response.body = vec![0; (last - first + 1) as usize];
            self.object
                .read_exact(&mut response.body)
                .map_err(|e| e.to_string())?;
            response.status = 206;
            response.content_range = Some((first, last, self.len));
        }
        Ok(response)
    }
}

/// Opens the pinned ecCodes library named by the BNGE_TEST_ECCODES_* variables.
#[cfg(all(feature = "snowpack-eccodes", target_arch = "x86_64"))]
fn real_decoder() -> Eccodes {
    use std::path::Path;

    let path = std::env::var_os("BNGE_TEST_ECCODES_LIB").unwrap();
    let version = std::env::var("BNGE_TEST_ECCODES_API")
        .unwrap()
        .parse()
        .unwrap();
    let sha = std::env::var("BNGE_TEST_ECCODES_SHA256").unwrap();
    let sha = std::array::from_fn(|i| u8::from_str_radix(&sha[i * 2..i * 2 + 2], 16).unwrap());
    let definitions = std::env::var_os("ECCODES_DEFINITION_PATH").unwrap();
    unsafe { Eccodes::open(Path::new(&path), version, sha, Path::new(&definitions)) }.unwrap()
}

/// Decodes a real NOAA lead (template 5.3, no packingError key) end to end.
/// BNGE_TEST_GFS_DIR holds f{lead:03}.idx and obj.grib2 for BNGE_TEST_GFS_CYCLE
/// and BNGE_TEST_GFS_LEAD (1 only: later leads need their predecessor).
#[cfg(all(feature = "snowpack-eccodes", target_arch = "x86_64"))]
#[test]
#[ignore = "requires the pinned ecCodes library and a saved GFS object"]
fn real_gfs_object_quantizes() {
    let decoder = real_decoder();
    let dir = std::path::PathBuf::from(std::env::var_os("BNGE_TEST_GFS_DIR").unwrap());
    let cycle = std::env::var("BNGE_TEST_GFS_CYCLE")
        .unwrap()
        .parse()
        .unwrap();
    let lead: u8 = std::env::var("BNGE_TEST_GFS_LEAD")
        .unwrap()
        .parse()
        .unwrap();
    let object = std::fs::File::open(dir.join("obj.grib2")).unwrap();
    let mut transport = SavedObject {
        idx: std::fs::read(dir.join(format!("f{lead:03}.idx"))).unwrap(),
        len: object.metadata().unwrap().len(),
        object,
    };
    let hour = fetch_gfs_hour(cycle, lead, &mut transport, &decoder, &mut |_| {})
        .unwrap_or_else(|e| panic!("{e}"));
    for field in [
        Field::Land,
        Field::Humidity,
        Field::Cloud,
        Field::Precip,
        Field::Sun,
    ] {
        let error = hour.plane(field).unwrap().error;
        println!("{} packing error {error:e}", SPECS[field as usize].name);
        assert!(error > 0.0 && error <= 0.5);
    }
    let grid = hour.quantize(None).unwrap_or_else(|e| panic!("{e}"));
    decoder.verify_after().unwrap();
    println!("{:?}", grid.failure_counts());
    let (mut cells, mut rejected, mut missing) = (0, 0, [0usize; NF]);
    for cj in 0..(NJ - 1) as u16 {
        for ci in 0..NI as u16 {
            let Some(cell) = grid.cell(ci, cj, 12, 12).unwrap() else {
                rejected += 1;
                continue;
            };
            cells += 1;
            for (f, &v) in cell.forcing.fields.iter().enumerate() {
                missing[f] += usize::from(v == MISSING);
            }
        }
    }
    println!("cells {cells} rejected {rejected} MISSING per field {missing:?}");
    // TW and SNOWWE are never sourced; snow.rs derives them.
    assert_eq!([missing[snow::F_TW], missing[snow::F_SNOWWE]], [cells; 2]);
    for (f, &n) in missing.iter().enumerate() {
        if ![snow::F_TW, snow::F_SNOWWE, snow::F_ZFREEZE].contains(&f) {
            assert_eq!(n, 0, "field {f}");
        }
    }
}

#[test]
fn shortfalls_under_half_an_output_step_read_as_zero() {
    let previous = fixture_hour(5, 0);
    let mut hour = fixture_hour(6, 0);
    let i = 720;
    for (field, kernel, step) in [
        (Field::Sun, SUN_KERNEL, 1.0),
        (Field::Precip, PRECIP_KERNEL, 0.01 / 3600.0),
    ] {
        let before = previous.plane(field).unwrap();
        let current = hour.planes[field as usize].as_mut().unwrap();
        assert_eq!((current.error, before.error), (0.0, 0.0));
        for (shortfall, expected) in [(0.0, Some(0.0)), (0.49, Some(0.0)), (0.51, None)] {
            current.values[i] = (before.values[i] * 5.0 - shortfall * step) / 6.0;
            let mean = hourly_mean((current, Some(before), 6), i, kernel);
            assert_eq!(mean, expected, "{} {shortfall}", SPECS[field as usize].name);
        }
        current.values[i] = (before.values[i] * 5.0 - 0.49 * step) / 6.0;
    }
    let grid = hour.quantize(Some(&previous)).unwrap();
    let fields = grid.points[i].forcing.unwrap().fields;
    assert_eq!([fields[snow::F_SW], fields[snow::F_PRECIP]], [0, 0]);
    assert_eq!(grid.failure_counts(), GfsFailureCounts::default());
}

/// SHA-256 over every cell with a land corner (rejections included) in cell order, and
/// the (valid, rejected) counts of land cells and all-sea cells. With `relaxed`, a valid land
/// cell with a relaxed contributing corner hashes as rejected (the ADAPTER_VERSION 4 view), and
/// the last value counts those cells.
#[cfg(all(feature = "snowpack-eccodes", target_arch = "x86_64"))]
fn land_cell_digest(grid: &GfsGrid, relaxed: Option<&[bool]>) -> (String, [usize; 4], usize) {
    use sha2::{Digest, Sha256};

    let mut hash = Sha256::new();
    let mut counts = [0; 4];
    let mut changed = 0;
    for cj in 0..NJ - 1 {
        for ci in 0..NI {
            let all_sea = grid
                .cell_points(ci, cj)
                .iter()
                .all(|point| point.land == Some(false));
            let mut cell = grid.cell(ci as u16, cj as u16, 12, 12).unwrap();
            counts[usize::from(all_sea) * 2 + usize::from(cell.is_none())] += 1;
            if all_sea {
                continue;
            }
            if let Some(relaxed) = relaxed {
                let west = (ci + NI / 2) % NI;
                let east = (west + 1) % NI;
                let hit = [(cj, west), (cj, east), (cj + 1, west), (cj + 1, east)]
                    .into_iter()
                    .map(|(row, col)| row * NI + col)
                    .any(|i| grid.points[i].land == Some(true) && relaxed[i]);
                if hit && cell.is_some() {
                    changed += 1;
                    cell = None;
                }
            }
            hash.update((ci as u32).to_le_bytes());
            hash.update((cj as u32).to_le_bytes());
            match cell {
                None => hash.update([0]),
                Some(cell) => {
                    hash.update([1, u8::from(cell.is_sea)]);
                    hash.update(cell.forcing.z_cell.to_le_bytes());
                    for v in cell.forcing.fields {
                        hash.update(v.to_le_bytes());
                    }
                }
            }
        }
    }
    let digest = hash.finalize();
    (
        digest.iter().map(|b| format!("{b:02x}")).collect(),
        counts,
        changed,
    )
}

/// Cosine of the solar zenith angle at grid point i and UTC hour t (hours since the epoch).
#[cfg(all(feature = "snowpack-eccodes", target_arch = "x86_64"))]
fn cos_zenith(i: usize, t: f64) -> f64 {
    let lat = (90.0 - 0.25 * (i / NI) as f64).to_radians();
    let lon = 0.25 * (i % NI) as f64;
    let day = (t / 24.0).rem_euclid(365.2425);
    let decl = (-23.44f64).to_radians() * (std::f64::consts::TAU / 365.2425 * (day + 10.0)).cos();
    let hour_angle = ((t.rem_euclid(24.0) + lon / 15.0 - 12.0) * 15.0).to_radians();
    lat.sin() * decl.sin() + lat.cos() * decl.cos() * hour_angle.cos()
}

/// Replays one archived cycle's catch-up records f001-f006 (valid H0-5..H0 for H0 = cycle + 6)
/// from saved sparse objects. BNGE_TEST_GFS_SEQ_DIR holds fNNN/fNNN.idx and fNNN/obj.grib2 for
/// BNGE_TEST_GFS_CYCLE; absent messages are zero-filled holes. A lead holding all 13 messages is
/// quantized with its predecessor. A lead holding only the PRATE and DSWRF means still carries
/// the de-averaging chain. Prints bitmap-missing counts per field over land and sea points,
/// hourly mean sanity, failure and fill counts, MISSING per field and a digest of the land cells.
#[cfg(all(feature = "snowpack-eccodes", target_arch = "x86_64"))]
#[test]
#[ignore = "requires the pinned ecCodes library and saved GFS objects"]
fn real_gfs_catch_up_sequence() {
    use std::io::{Read, Seek, SeekFrom};

    let decoder = real_decoder();
    let dir = std::path::PathBuf::from(std::env::var_os("BNGE_TEST_GFS_SEQ_DIR").unwrap());
    let cycle: u32 = std::env::var("BNGE_TEST_GFS_CYCLE")
        .unwrap()
        .parse()
        .unwrap();
    let h0 = snowpack::h0_parse(&cycle.to_string()).unwrap() + CYCLE_HOURS;
    let weights: Vec<f64> = (0..POINTS)
        .map(|i| (90.0 - 0.25 * (i / NI) as f64).to_radians().cos())
        .collect();
    let mut land: Option<Vec<bool>> = None;
    let mut previous: Option<GfsHour> = None;
    let mut quantized = 0;
    let mut problems = Vec::new();
    for lead in 1..=CYCLE_HOURS as u8 {
        let valid = h0 - CYCLE_HOURS + u32::from(lead);
        assert_eq!(gfs_source_hour(h0, valid), Ok((cycle, lead)));
        let sub = dir.join(format!("f{lead:03}"));
        let idx = std::fs::read(sub.join(format!("f{lead:03}.idx"))).unwrap();
        let mut object = std::fs::File::open(sub.join("obj.grib2")).unwrap();
        let len = object.metadata().unwrap().len();
        let mut planes: [Option<Plane>; FIELD_COUNT] = std::array::from_fn(|_| None);
        for range in gfs_ranges(cycle, lead, &idx, len).unwrap() {
            let mut body = vec![0; (range.last - range.first + 1) as usize];
            object.seek(SeekFrom::Start(range.first)).unwrap();
            object.read_exact(&mut body).unwrap();
            if body.starts_with(b"GRIB") {
                planes[range.field] = Some(decoder.decode(cycle, lead, &range, &body).unwrap());
            }
        }
        let hour = GfsHour {
            cycle,
            lead,
            planes,
        };
        if let Some(plane) = hour.plane(Field::Land) {
            land = Some(plane.values.iter().map(|&v| v >= 0.5).collect());
        }
        let land = land.as_ref().expect("the first lead holds LAND");
        let present: Vec<_> = (0..FIELD_COUNT)
            .filter(|&f| hour.planes[f].is_some())
            .collect();
        println!(
            "== {cycle} f{lead:03} valid {}: {} of {FIELD_COUNT} messages",
            snowpack::h0_text(valid),
            present.len()
        );
        for &f in &present {
            let values = &hour.planes[f].as_ref().unwrap().values;
            let (mut on_land, mut on_sea) = (0, 0);
            for (i, v) in values.iter().enumerate() {
                if v.is_nan() {
                    *if land[i] { &mut on_land } else { &mut on_sea } += 1;
                }
            }
            println!(
                "  {} {}: bitmap-missing land {on_land} sea {on_sea}",
                SPECS[f].name, SPECS[f].level
            );
        }
        let sea_points = land.iter().filter(|&&l| !l).count();
        println!(
            "  land points {} sea points {sea_points}",
            POINTS - sea_points
        );
        // Points the ADAPTER_VERSION 4 rule (packing error only) rejected and this rule accepts.
        let mut relaxed = vec![false; POINTS];
        for (field, unit, kernel) in [
            (Field::Precip, 3600.0, PRECIP_KERNEL),
            (Field::Sun, 1.0, SUN_KERNEL),
        ] {
            let current = hour.plane(field).unwrap();
            let hours = lead - current.start;
            let before = (hours > 1).then(|| {
                previous
                    .as_ref()
                    .and_then(|p| p.plane(field))
                    .filter(|p| p.start == current.start)
                    .expect("the previous lead's matching mean")
            });
            let (mut rejected, mut clamped, mut max) = (0, 0, 0.0f64);
            // Rejected cancellations below -error: (raw hourly value in output units, on land).
            let (mut negative_input, mut cancelled) = (0, Vec::new());
            let (mut sum, mut weight) = (0.0, 0.0);
            let (mut night, mut night_lit, mut day, mut day_dark) = (0, 0, 0, 0);
            let (mut day_sum, mut toa_sum) = (0.0, 0.0);
            for i in 0..POINTS {
                let strict = before.is_none_or(|b| {
                    let raw =
                        current.values[i] * f64::from(hours) - b.values[i] * f64::from(hours - 1);
                    raw >= -(current.error * f64::from(hours) + b.error * f64::from(hours - 1))
                });
                let Some(value) = hourly_mean((current, before, hours), i, kernel) else {
                    rejected += 1;
                    match before {
                        Some(b) if current.values[i] >= 0.0 && b.values[i] >= 0.0 => {
                            let raw = current.values[i] * f64::from(hours)
                                - b.values[i] * f64::from(hours - 1);
                            cancelled.push((raw * unit, land[i]));
                        }
                        _ => negative_input += 1,
                    }
                    continue;
                };
                relaxed[i] |= !strict;
                if let Some(before) = before {
                    let raw = current.values[i] * f64::from(hours)
                        - before.values[i] * f64::from(hours - 1);
                    clamped += usize::from(raw < 0.0);
                }
                let value = value * unit;
                max = max.max(value);
                sum += value * weights[i];
                weight += weights[i];
                if field == Field::Sun {
                    let t = f64::from(valid);
                    let (a, b) = (cos_zenith(i, t - 1.0), cos_zenith(i, t));
                    if a < -0.05 && b < -0.05 {
                        night += 1;
                        night_lit += usize::from(value > 1.0);
                    } else if a > 0.2 && b > 0.2 {
                        day += 1;
                        day_dark += usize::from(value <= 0.0);
                        day_sum += value;
                        toa_sum += 1361.0 * cos_zenith(i, t - 0.5);
                    }
                }
            }
            let mean = sum / weight;
            println!(
                "  hourly {}: rejected {rejected} clamped-to-0 {clamped} max {max:.3} area mean {mean:.4} {}",
                SPECS[field as usize].name,
                if field == Field::Sun { "W/m2" } else { "mm/h" }
            );
            if rejected != 0 {
                cancelled.sort_by(|a, b| a.0.total_cmp(&b.0));
                // Half and one quantum of the kernel unit (0.01 mm or 1 W/m2).
                let quantum = if field == Field::Sun { 1.0 } else { 0.01 };
                let within = |q: f64| cancelled.iter().filter(|c| c.0 >= -q).count();
                println!(
                    "    rejected: negative input {negative_input}, cancellations {} (land {}), min {:.4} median {:.4}, within half quantum {} within one quantum {}",
                    cancelled.len(),
                    cancelled.iter().filter(|c| c.1).count(),
                    cancelled.first().map_or(0.0, |c| c.0),
                    cancelled.get(cancelled.len() / 2).map_or(0.0, |c| c.0),
                    within(quantum / 2.0),
                    within(quantum)
                );
            }
            if field == Field::Sun {
                println!(
                    "  DSWRF night points {night} with >1 W/m2 {night_lit}; day points {day} with 0 W/m2 {day_dark}; day mean / TOA {:.3}",
                    day_sum / toa_sum
                );
                if night == 0 || day == 0 || night_lit * 1000 > night || day_dark * 1000 > day {
                    problems.push(format!("f{lead:03} DSWRF day/night pattern"));
                }
            } else if !(0.02..0.5).contains(&mean) {
                problems.push(format!("f{lead:03} global precipitation {mean} mm/h"));
            }
        }
        if present.len() == FIELD_COUNT {
            let grid = match hour.quantize(previous.as_ref()) {
                Ok(grid) => grid,
                Err(e) => {
                    problems.push(e);
                    previous = Some(hour);
                    continue;
                }
            };
            quantized += 1;
            let counts = grid.failure_counts();
            println!("  {counts:?}");
            let depth = &hour.plane(Field::Depth).unwrap().values;
            let sea_nan = |i: usize| !land[i] && depth[i].is_nan();
            let pole = |row: usize| usize::from((row..row + NI).any(sea_nan));
            let expected =
                (NI..POINTS - NI).filter(|&i| sea_nan(i)).count() + pole(0) + pole(POINTS - NI);
            if counts.sea_snod_zero_points != expected {
                problems.push(format!("f{lead:03} sea SNOD fills {expected}"));
            }
            let land_nan = (0..POINTS)
                .filter(|&i| land[i] && depth[i].is_nan())
                .count();
            if land_nan != 0 {
                problems.push(format!("f{lead:03} {land_nan} land points lack SNOD"));
            }
            let (mut cells, mut missing) = (0, [0usize; NF]);
            for cj in 0..(NJ - 1) as u16 {
                for ci in 0..NI as u16 {
                    if let Some(cell) = grid.cell(ci, cj, 12, 12).unwrap() {
                        cells += 1;
                        for (f, &v) in cell.forcing.fields.iter().enumerate() {
                            missing[f] += usize::from(v == MISSING);
                        }
                    }
                }
            }
            let (digest, cell_counts, _) = land_cell_digest(&grid, None);
            let (strict, _, changed) = land_cell_digest(&grid, Some(relaxed.as_slice()));
            println!("  cells {cells} MISSING per field {missing:?}");
            println!(
                "  land cells {} rejected {}, all-sea cells {} rejected {}; land digest {digest}",
                cell_counts[0], cell_counts[1], cell_counts[2], cell_counts[3]
            );
            println!(
                "  relaxed points {} (land {}); land cells changed {changed}; v4-view digest {strict}",
                relaxed.iter().filter(|&&r| r).count(),
                (0..POINTS).filter(|&i| relaxed[i] && land[i]).count()
            );
            if counts.bad_cells * 10 > CELLS * MAX_BAD_PERMILLE / 1000 {
                problems.push(format!("f{lead:03} {} bad land cells", counts.bad_cells));
            }
        }
        previous = Some(hour);
    }
    decoder.verify_after().unwrap();
    assert!(quantized >= 2, "a full f001 and a full later lead");
    assert!(problems.is_empty(), "{problems:?}");
}
