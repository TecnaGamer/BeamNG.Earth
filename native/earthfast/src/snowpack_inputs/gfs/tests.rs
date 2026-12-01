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
    assert_eq!(
        gfs_ranges(CYCLE, 0, analysis.as_bytes(), GRIB.len() as u64)
            .unwrap()
            .len(),
        FIELD_COUNT - 2
    );
    assert!(gfs_ranges(CYCLE + 6, 1, IDX, GRIB.len() as u64).is_err());
    assert!(gfs_ranges(CYCLE, 2, IDX, GRIB.len() as u64).is_err());
    assert!(gfs_ranges(CYCLE, 1, IDX, 100).is_err());
    let text = std::str::from_utf8(IDX).unwrap().replace("2:203:", "2:0:");
    assert_ne!(text.as_bytes(), IDX);
    assert!(gfs_ranges(CYCLE, 1, text.as_bytes(), GRIB.len() as u64).is_err());
    assert!(gfs_url(2026023000, 0).is_err());
    assert!(gfs_url(CYCLE, MAX_LEAD + 1).is_err());
    println!(
        "GFS sample index {} B, GRIB2 object {} B",
        IDX.len(),
        GRIB.len()
    );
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
    let mut h = fixture_hour(1, 0);
    let grid = h.quantize(None).unwrap();
    assert_eq!(grid.cell(0, 0, 18, 12).unwrap(), Some(GOLDEN));
    assert_eq!(
        h.quantize(None).unwrap().cell(0, 0, 18, 12).unwrap(),
        Some(GOLDEN)
    );
    assert_eq!(grid.cell(10, 10, 0, 1).unwrap(), None);
    assert!(grid.cell(0, 0, 24, 1).is_err());
    assert!(grid.cell(1440, 0, 0, 1).is_err());
    h.planes[Field::Cloud as usize].as_mut().unwrap().values[720] = 100.01;
    assert!(h.quantize(None).is_err());
    assert_eq!(mean(-5, 2), -3);
    assert_eq!(mean(4, 3), 1);

    // The cells adjacent to the 0E longitude seam wrap between i=1439 and i=0.
    let mut points = vec![None; NI * NJ];
    points[0] = Some(GOLDEN);
    points[1439] = Some(Forcing {
        z_cell: 108,
        ..GOLDEN
    });
    let seam = GfsGrid { points };
    assert_eq!(seam.cell(719, 0, 18, 12).unwrap().unwrap().z_cell, 105);
}

#[test]
fn deaverages_before_quantizing() {
    let h1 = fixture_hour(1, 0);
    let mut h2 = fixture_hour(2, 0);
    let i = 720;
    h2.planes[Field::Sun as usize].as_mut().unwrap().values[i] = 99.0;
    assert!(h2.quantize(None).is_err());
    let result = h2.quantize(Some(&h1)).unwrap();
    assert_eq!(result.points[i].unwrap().fields[snow::F_SW], 75);
    assert_eq!(
        result.cell(0, 0, 18, 12).unwrap().unwrap().fields[snow::F_SW],
        111
    );
    h2.planes[Field::Sun as usize].as_mut().unwrap().values[i] = 0.0;
    assert!(h2.quantize(Some(&h1)).is_err());

    let mut analysis = h1;
    analysis.lead = 0;
    analysis.planes[Field::Precip as usize] = None;
    analysis.planes[Field::Sun as usize] = None;
    let row = analysis
        .quantize(None)
        .unwrap()
        .cell(0, 0, 0, 1)
        .unwrap()
        .unwrap();
    assert_eq!(row.fields[snow::F_SW], MISSING);
    assert_eq!(row.fields[snow::F_PRECIP], MISSING);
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
        hour.quantize(None).unwrap().cell(0, 0, 18, 12).unwrap(),
        Some(GOLDEN)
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
    let path = std::env::var_os("BNGE_TEST_ECCODES_LIB").expect("absolute ecCodes library path");
    let version = std::env::var("BNGE_TEST_ECCODES_API")
        .unwrap()
        .parse()
        .unwrap();
    let decoder = unsafe { Eccodes::open(std::path::Path::new(&path), version) }.unwrap();
    let mut transport = FixtureTransport {
        ignore_range: false,
        ranges: 0,
    };
    let hour = fetch_gfs_hour(CYCLE, 1, &mut transport, &decoder, &mut |_| {}).unwrap();
    let grid = hour.quantize(None).unwrap();
    assert_eq!(grid.cell(0, 0, 18, 12).unwrap(), Some(GOLDEN));
}
