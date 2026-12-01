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
        }
    );
    assert!(grid.cell(0, 0, 0, 1).unwrap().is_none());
    assert!(grid.cell(10, 10, 0, 1).unwrap().is_none());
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
    assert_eq!(hourly_mean((current, Some(before), 6), i), None);
    current.error = 0.25;
    current.values[i] = before.values[i] * 5.0 / 6.0 - 0.125;
    assert_eq!(hourly_mean((current, Some(before), 6), i), Some(0.0));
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

/// Decodes a real NOAA lead (template 5.3, no packingError key) end to end.
/// BNGE_TEST_GFS_DIR holds f{lead:03}.idx and obj.grib2 for BNGE_TEST_GFS_CYCLE
/// and BNGE_TEST_GFS_LEAD (1 only: later leads need their predecessor).
#[cfg(all(feature = "snowpack-eccodes", target_arch = "x86_64"))]
#[test]
#[ignore = "requires the pinned ecCodes library and a saved GFS object"]
fn real_gfs_object_quantizes() {
    use std::path::Path;

    let path = std::env::var_os("BNGE_TEST_ECCODES_LIB").unwrap();
    let version = std::env::var("BNGE_TEST_ECCODES_API")
        .unwrap()
        .parse()
        .unwrap();
    let sha = std::env::var("BNGE_TEST_ECCODES_SHA256").unwrap();
    let sha = std::array::from_fn(|i| u8::from_str_radix(&sha[i * 2..i * 2 + 2], 16).unwrap());
    let definitions = std::env::var_os("ECCODES_DEFINITION_PATH").unwrap();
    let decoder =
        unsafe { Eccodes::open(Path::new(&path), version, sha, Path::new(&definitions)) }.unwrap();
    let dir = std::path::PathBuf::from(std::env::var_os("BNGE_TEST_GFS_DIR").unwrap());
    let cycle = std::env::var("BNGE_TEST_GFS_CYCLE").unwrap().parse().unwrap();
    let lead: u8 = std::env::var("BNGE_TEST_GFS_LEAD").unwrap().parse().unwrap();
    let object = std::fs::File::open(dir.join("obj.grib2")).unwrap();
    let mut transport = SavedObject {
        idx: std::fs::read(dir.join(format!("f{lead:03}.idx"))).unwrap(),
        len: object.metadata().unwrap().len(),
        object,
    };
    let hour = fetch_gfs_hour(cycle, lead, &mut transport, &decoder, &mut |_| {})
        .unwrap_or_else(|e| panic!("{e}"));
    for field in [Field::Land, Field::Humidity, Field::Cloud, Field::Precip, Field::Sun] {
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
