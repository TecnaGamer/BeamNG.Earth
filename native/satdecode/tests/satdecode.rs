mod common;

use std::cell::RefCell;
use std::ops::Range;

use common::{expected, fixture, Format, KEY_BYTES, NODE_HEADER};
use miniz_oxide::deflate::compress_to_vec_zlib;
use satdecode::cloud::{
    cclf_layer_fraction, cclf_total_fraction, goes_top_metres, himawari_top_metres, mask_fraction,
    CloudFields, MaskCount, MaskProduct,
};
use satdecode::hdf5::{FloatBits, Hdf5, RangeReader, SampleType};
use satdecode::projection::{
    Cld1Cell, GeoGrid, Geostationary, Goes, LatLon, Parallax, Pixel, Scan, ScanAxis, Uncorrected,
};
use satdecode::{Error, Result};
use sha2::{Digest, Sha256};
use wxsky_frames::Pixel as FramePixel;
use wxsky_frames::{CldPixel, Frame, Grid, Header, Phase, SourceInput, Tile, Vector};

#[derive(Default)]
struct Trace<'a> {
    bytes: &'a [u8],
    reads: RefCell<Vec<Range<u64>>>,
    fail_at: Option<u64>,
}

impl RangeReader for Trace<'_> {
    fn len(&self) -> u64 {
        self.bytes.len() as u64
    }

    fn read_exact_at(&self, offset: u64, out: &mut [u8]) -> std::io::Result<()> {
        self.reads
            .borrow_mut()
            .push(offset..offset + out.len() as u64);
        if self.fail_at == Some(offset) {
            return Err(std::io::ErrorKind::UnexpectedEof.into());
        }
        self.bytes.read_exact_at(offset, out)
    }
}

fn err<T>(result: Result<T>) -> Error {
    result.err().expect("expected rejection")
}

fn patch64(data: &mut [u8], at: usize, value: u64) {
    data[at..at + 8].copy_from_slice(&value.to_le_bytes());
}

#[test]
fn named_regions_decode_legacy_compact_and_all_shuffle_widths() {
    for format in [Format::Legacy, Format::Compact] {
        for (width, ty) in [
            (1, SampleType::I8),
            (2, SampleType::U16),
            (4, SampleType::F32),
        ] {
            let f = fixture(format, width);
            let source = Trace {
                bytes: &f.bytes,
                ..Trace::default()
            };
            let hdf = Hdf5::open(&source).unwrap();
            assert_eq!(err(hdf.variable("other")), Error::NotFound);
            let cloud = hdf.variable("CloudMask").unwrap();
            assert_eq!(cloud.shape(), [3, 5]);
            assert_eq!(cloud.chunk_shape(), [2, 3]);
            assert_eq!(cloud.sample_type(), ty);
            assert_eq!(
                cloud.attribute("test_scale"),
                Ok((SampleType::F64, &1.25f64.to_le_bytes()[..]))
            );
            assert_eq!(cloud.attribute("other"), Err(Error::NotFound));

            let (start, len) = f.chunk_ranges[3];
            let read = start as u64..(start + len) as u64;
            source.reads.borrow_mut().clear();
            assert_eq!(
                cloud.read_region(2..3, 3..5).unwrap(),
                expected(width, 2..3, 3..5)
            );
            assert_eq!(&*source.reads.borrow(), &[read]);
            assert_eq!(
                cloud.read_region(1..3, 2..5).unwrap(),
                expected(width, 1..3, 2..5)
            );
            assert_eq!(
                cloud.read_region(0..3, 0..5).unwrap(),
                expected(width, 0..3, 0..5)
            );
            assert_eq!(cloud.read_region(1..1, 0..5), Err(Error::Range));
            assert_eq!(cloud.read_region(0..3, 0..usize::MAX), Err(Error::Range));
        }
    }
}

#[test]
fn packed_axes_drive_the_scan_grid() {
    let f = fixture(Format::Compact, 1);
    let hdf = Hdf5::open(f.bytes.as_slice()).unwrap();
    let x = hdf.coordinate_axis("x").unwrap();
    assert_eq!(x.packed, [-10, -5, 0, 5, 10]);
    assert_eq!(x.scale, FloatBits::F32(0.000_056f32.to_bits()));
    let x = ScanAxis::from_packed(&x).unwrap();
    assert_eq!((x.origin, x.step, x.len), (-560_000_008, 280_000_004, 5));
    let y = ScanAxis::from_packed(&hdf.coordinate_axis("y").unwrap()).unwrap();
    assert_eq!((y.origin, y.step, y.len), (280_000_004, -280_000_004, 3));
    let grid = GeoGrid::goes_from_file(&hdf, Goes::East).unwrap();
    assert_eq!(grid.shape(), [3, 5]);
    let point = LatLon {
        lat: 0,
        lon: -75_000_000,
    };
    let pixel = Pixel { row: 1, col: 2 };
    assert_eq!(grid.point_to_pixel(point), Some(pixel));
    assert_eq!(grid.pixel_to_point(pixel), Some(point));
    assert!(grid
        .pixel_to_point(Pixel {
            row: u16::MAX,
            col: 0
        })
        .is_none());

    let mut broken = f.bytes;
    broken[f.x + 2] ^= 1;
    let hdf = Hdf5::open(broken.as_slice()).unwrap();
    assert_eq!(err(GeoGrid::goes_from_file(&hdf, Goes::East)), Error::Grid);
}

#[test]
fn truncations_and_failed_ranges_are_errors() {
    for format in [Format::Legacy, Format::Compact] {
        let f = fixture(format, 1);
        for end in 0..f.bytes.len() {
            assert!(
                Hdf5::open(&f.bytes[..end]).is_err(),
                "accepted truncated end {end}"
            );
        }
        let source = Trace {
            bytes: &f.bytes,
            fail_at: Some(f.first_chunk as u64),
            ..Trace::default()
        };
        let hdf = Hdf5::open(&source).unwrap();
        assert_eq!(
            hdf.variable("CloudMask").unwrap().read_region(0..1, 0..1),
            Err(Error::Read)
        );
    }
}

#[test]
fn malformed_trees_and_tree_cycles_are_rejected() {
    let f = fixture(Format::Legacy, 1);
    let child_pointer = f.index + NODE_HEADER + KEY_BYTES;
    let first_data = f.leaf + NODE_HEADER + KEY_BYTES;
    let second_key = first_data + 8;
    for (at, value, error) in [
        (child_pointer, f.index as u64, Error::Cycle),
        (child_pointer, u64::MAX, Error::Range),
        (first_data, f.leaf as u64, Error::Malformed),
        (second_key + 16, 0, Error::Malformed),
        (second_key + 24, 1, Error::Malformed),
        (f.leaf + 8, f.leaf as u64, Error::Cycle),
    ] {
        let mut data = f.bytes.clone();
        patch64(&mut data, at, value);
        assert_eq!(
            err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
            error
        );
    }
    let mut data = f.bytes.clone();
    data[f.index + 4] = 2;
    assert_eq!(
        err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
        Error::Malformed
    );

    let mut data = f.bytes;
    data[f.leaf + 6..f.leaf + 8].copy_from_slice(&65u16.to_le_bytes());
    assert_eq!(
        err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
        Error::Malformed
    );
}

#[test]
fn sparse_chunk_index_returns_missing_only_for_the_requested_chunk() {
    let mut f = fixture(Format::Legacy, 1);
    f.bytes[f.leaf + 6..f.leaf + 8].copy_from_slice(&1u16.to_le_bytes());
    let hdf = Hdf5::open(f.bytes.as_slice()).unwrap();
    let cloud = hdf.variable("CloudMask").unwrap();
    assert_eq!(cloud.read_region(0..1, 0..1), Ok(vec![0]));
    assert_eq!(cloud.read_region(0..1, 3..4), Err(Error::MissingChunk));
}

#[test]
fn root_link_and_object_continuation_cycles_are_rejected() {
    let f = fixture(Format::Legacy, 1);
    let mut data = f.bytes.clone();
    patch64(&mut data, f.root_link, f.root as u64);
    assert_eq!(err(Hdf5::open(data.as_slice())), Error::Cycle);

    let mut data = f.bytes;
    patch64(&mut data, f.continuation, f.variable as u64);
    assert_eq!(
        err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
        Error::Cycle
    );
}

#[test]
fn unsupported_messages_layouts_filters_and_huge_dimensions_are_rejected() {
    let f = fixture(Format::Legacy, 1);
    for (at, value, error) in [
        (f.variable, 3, Error::Unsupported),    // object-header version
        (f.layout, 4, Error::Unsupported),      // layout version
        (f.layout + 1, 0, Error::Unsupported),  // compact data
        (f.filters + 1, 3, Error::Unsupported), // extra filter
        (f.filters + 8, 3, Error::Unsupported), // filter ID
        (f.leaf + NODE_HEADER + 4, 1, Error::Unsupported), // skipped filter
        (f.dims - 8, 127, Error::Unsupported),  // unknown message
        (f.dims - 4, 2, Error::Unsupported),    // shared message
    ] {
        let mut data = f.bytes.clone();
        data[at] = value;
        assert_eq!(
            err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
            error
        );
    }
    let mut data = f.bytes.clone();
    patch64(&mut data, f.dims + 8, u64::MAX);
    assert_eq!(
        err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
        Error::Limit
    );

    let mut data = f.bytes;
    data[f.layout + 11..f.layout + 15].copy_from_slice(&8192u32.to_le_bytes());
    data[f.layout + 15..f.layout + 19].copy_from_slice(&8192u32.to_le_bytes());
    assert_eq!(
        err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
        Error::Limit
    );
}

#[test]
fn compact_metadata_checksums_cover_superblock_header_and_continuation() {
    let f = fixture(Format::Compact, 1);
    for at in [44, f.root + 9] {
        let mut data = f.bytes.clone();
        data[at] ^= 1;
        assert_eq!(err(Hdf5::open(data.as_slice())), Error::Checksum);
    }
    for at in [f.variable + 9, f.extra + 5] {
        let mut data = f.bytes.clone();
        data[at] ^= 1;
        assert_eq!(
            err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
            Error::Checksum
        );
    }
}

#[test]
fn zlib_bombs_short_streams_bad_checksum_and_trailing_bytes_are_rejected() {
    let f = fixture(Format::Legacy, 1);
    let (_, len) = f.chunk_ranges[0];
    let mut bad_checksum = f.bytes[f.first_chunk..f.first_chunk + len].to_vec();
    bad_checksum[len - 1] ^= 1;
    for stream in [
        compress_to_vec_zlib(&[0; 4096], 9),
        compress_to_vec_zlib(&[0; 5], 1),
        bad_checksum,
        [&f.bytes[f.first_chunk..f.first_chunk + len], &[0, 1][..]].concat(),
        f.bytes[f.first_chunk..f.first_chunk + len - 1].to_vec(),
    ] {
        let mut data = f.bytes.clone();
        let address = data.len() as u64;
        data.extend(&stream);
        let eof = data.len() as u64;
        patch64(&mut data, 40, eof);
        patch64(&mut data, f.leaf + NODE_HEADER + KEY_BYTES, address);
        let key = f.leaf + NODE_HEADER;
        data[key..key + 4].copy_from_slice(&(stream.len() as u32).to_le_bytes());
        let hdf = Hdf5::open(data.as_slice()).unwrap();
        assert_eq!(
            hdf.variable("CloudMask").unwrap().read_region(0..1, 0..1),
            Err(Error::Compression)
        );
    }
    let mut data = f.bytes;
    let key = f.leaf + NODE_HEADER;
    data[key..key + 4].copy_from_slice(&u32::MAX.to_le_bytes());
    assert_eq!(
        err(Hdf5::open(data.as_slice()).unwrap().variable("CloudMask")),
        Error::Limit
    );
}

const EAST: [(LatLon, Scan); 5] = [
    (ll(0, -75_000_000), sc(0, 0)),
    (
        ll(40_000_000, -100_000_000),
        sc(-54_432_847_958, 107_665_812_603),
    ),
    (
        ll(-30_000_000, -60_000_000),
        sc(38_692_768_176, -85_882_891_593),
    ),
    (
        ll(72_000_000, -70_000_000),
        sc(4_239_012_112, 149_242_148_510),
    ),
    (
        ll(-70_000_000, -130_000_000),
        sc(-43_323_845_727, -144_934_868_684),
    ),
];

const WEST: [(LatLon, Scan); 4] = [
    (ll(0, -137_000_000), sc(0, 0)),
    (
        ll(60_000_000, -150_000_000),
        sc(-18_235_616_355, 139_940_199_059),
    ),
    (
        ll(20_000_000, 179_000_000),
        sc(-109_419_133_513, 57_206_545_696),
    ),
    (
        ll(-45_000_000, 174_000_000),
        sc(-86_197_034_884, -113_976_026_194),
    ),
];

const HIMAWARI: [(LatLon, Scan); 6] = [
    (ll(0, 140_700_000), sc(0, 0)),
    (
        ll(35_000_000, 139_750_000),
        sc(-2_347_943_424, 98_178_701_679),
    ),
    (
        ll(-33_870_000, 151_210_000),
        sc(26_163_277_268, -95_329_045_253),
    ),
    (
        ll(12_000_000, -179_000_000),
        sc(107_476_972_631, 35_002_240_122),
    ),
    (
        ll(60_000_000, 95_000_000),
        sc(-57_239_730_816, 136_666_349_897),
    ),
    (
        ll(-60_000_000, 95_000_000),
        sc(-57_239_730_816, -136_666_349_897),
    ),
];

const fn ll(lat: i32, lon: i32) -> LatLon {
    LatLon { lat, lon }
}
const fn sc(x: i64, y: i64) -> Scan {
    Scan { x, y }
}

fn navigation_cases() -> [(Geostationary, &'static [(LatLon, Scan)]); 3] {
    [
        (Geostationary::goes(Goes::East), &EAST),
        (Geostationary::goes(Goes::West), &WEST),
        (Geostationary::himawari9(), &HIMAWARI),
    ]
}

#[test]
fn projection_goldens_match_independent_ellipsoid_vectors() {
    for (projection, vectors) in navigation_cases() {
        for &(point, reference) in vectors {
            let projected = projection.project(point).unwrap();
            assert!(
                projected.x.abs_diff(reference.x) <= 1 && projected.y.abs_diff(reference.y) <= 1,
                "{point:?}: {projected:?}, expected {reference:?}"
            );
            assert_eq!(projection.unproject(reference), Some(point));
        }
    }
    let projection = Geostationary::himawari9();
    assert_eq!(
        projection.project(ll(12_000_000, 181_000_000)),
        projection.project(ll(12_000_000, -179_000_000))
    );
}

#[test]
fn projection_limb_and_off_disk_goldens() {
    let east = Geostationary::goes(Goes::East);
    let west = Geostationary::goes(Goes::West);
    let hima = Geostationary::himawari9();
    for (projection, visible, off_disk, limb) in [
        (east, ll(0, 6_299_000), ll(0, 6_310_000), 151_852_080_190),
        (
            west,
            ll(0, 141_710_000),
            ll(0, 141_690_000),
            151_852_080_190,
        ),
        (
            hima,
            ll(0, -138_002_000),
            ll(0, -137_999_000),
            151_852_660_894,
        ),
    ] {
        assert!(projection.project(visible).is_some());
        assert_eq!(projection.project(off_disk), None);
        assert!(projection.unproject(sc(limb - 10, 0)).is_some());
        assert_eq!(projection.unproject(sc(limb + 10, 0)), None);
        assert_eq!(
            projection.unproject(sc(140_000_000_000, 140_000_000_000)),
            None
        );
        assert_eq!(projection.unproject(sc(i64::MIN, 0)), None);
        assert_eq!(projection.project(ll(90_000_001, 0)), None);
    }
    assert!((east.unproject(sc(151_852_080_184, 0)).unwrap().lon - 6_299_011).abs() <= 3);
}

#[test]
fn pixel_lattice_and_parallax_use_declared_centers_and_height() {
    let grid = GeoGrid::himawari9_2km();
    assert_eq!(grid.shape(), [5500, 5500]);
    assert!(grid.pixel_to_point(Pixel { row: 0, col: 0 }).is_none());
    let center = grid.point_to_pixel(ll(0, 140_700_000)).unwrap();
    assert_eq!(
        center,
        Pixel {
            row: 2750,
            col: 2750
        }
    );
    let japan = grid.point_to_pixel(ll(35_000_000, 139_750_000)).unwrap();
    assert_eq!(
        japan,
        Pixel {
            row: 993,
            col: 2707
        }
    );
    assert_eq!(
        grid.point_to_pixel(grid.pixel_to_point(japan).unwrap()),
        Some(japan)
    );
    let cell = Cld1Cell::from_point(ll(0, 140_700_000)).unwrap();
    assert_eq!(Cld1Cell::from_point(cell.center().unwrap()), Some(cell));
    assert!(grid.cld1_to_pixel(cell).is_some());
    assert_eq!(
        Cld1Cell::from_point(ll(72_000_000, 180_000_000)),
        Some(Cld1Cell { row: 0, col: 0 })
    );
    assert_eq!(Cld1Cell::from_point(ll(-72_000_000, 0)), None);
    assert_eq!(Cld1Cell::from_point(ll(0, -180_000_001)).unwrap().col, 7199);
    assert_eq!(Cld1Cell { row: 2880, col: 0 }.center(), None);

    struct Witness;
    impl Parallax for Witness {
        fn correct(&self, _: Geostationary, surface: LatLon, top: Option<i32>) -> Option<LatLon> {
            assert_eq!(top, Some(4_200));
            Some(ll(surface.lat, surface.lon + 50_000))
        }
    }
    let nominal = grid.pixel_to_cld1(japan, Some(4200), &Uncorrected).unwrap();
    let shifted = grid.pixel_to_cld1(japan, Some(4200), &Witness).unwrap();
    assert_eq!(shifted.col, nominal.col + 1);
}

#[test]
fn cloud_masks_layers_top_and_packing_are_integer() {
    for (product, fill) in [
        (MaskProduct::GoesAcm, 255),
        (MaskProduct::HimawariCmsk, 128),
    ] {
        assert_eq!(mask_fraction(product, &[]), Ok(255));
        assert_eq!(mask_fraction(product, &[fill]), Ok(255));
        assert_eq!(mask_fraction(product, &[0, 1, 2, 3, fill]), Ok(94));
        assert_eq!(mask_fraction(product, &[2, 3]), Ok(188));
        assert_eq!(mask_fraction(product, &[4]), Err(Error::Sample));
    }
    assert_eq!(cclf_layer_fraction(25), Ok(63));
    assert_eq!(cclf_layer_fraction(100), Ok(250));
    assert_eq!(cclf_layer_fraction(255), Ok(255));
    assert_eq!(cclf_layer_fraction(101), Err(Error::Sample));
    assert_eq!(cclf_total_fraction(32768), Ok(125));
    assert_eq!(cclf_total_fraction(65535), Ok(255));
    assert_eq!(cclf_total_fraction(65531), Err(Error::Sample));
    assert_eq!(goes_top_metres(1000), Ok(Some(305)));
    assert_eq!(goes_top_metres(65535), Ok(None));
    assert_eq!(himawari_top_metres((-999.0f32).to_bits()), Ok(None));
    assert_eq!(himawari_top_metres((-1.5f32).to_bits()), Ok(Some(-2)));
    assert_eq!(himawari_top_metres(299.5f32.to_bits()), Ok(Some(300)));
    assert_eq!(himawari_top_metres(f32::NAN.to_bits()), Err(Error::Sample));
    assert_eq!(cloud_fields().cld1_pixel(255), Ok(CldPixel::NO_COVERAGE));
    assert_eq!(cloud_fields().cld1_pixel(251), Err(Error::Sample));
    assert_eq!(cloud_fields().cld1_pixel(0).unwrap().sq, 161);
}

fn cloud_fields() -> CloudFields {
    CloudFields {
        top_metres_msl: Some(4200),
        phase: Phase::Ice,
        layers: 4,
        opaque: true,
        satellite: 1,
        quality: 20,
    }
}

#[test]
fn digest_selftest() {
    let mut hash = Sha256::new();
    hash.update(b"satdecode-v1\0");
    for (projection, vectors) in navigation_cases() {
        for &(point, golden_scan) in vectors {
            let actual_scan = projection.project(point).unwrap();
            for value in [actual_scan.x, actual_scan.y] {
                hash.update(value.to_le_bytes());
            }
            let location = projection.unproject(golden_scan).unwrap();
            for value in [location.lat, location.lon] {
                hash.update(value.to_le_bytes());
            }
        }
    }
    let f = fixture(Format::Legacy, 1);
    let hdf = Hdf5::open(f.bytes.as_slice()).unwrap();
    let grid = GeoGrid::goes_from_file(&hdf, Goes::East).unwrap();
    let rows = 1..3;
    let cols = 2..5;
    let raw = hdf
        .variable("CloudMask")
        .unwrap()
        .read_region(rows.clone(), cols.clone())
        .unwrap();
    hash.update(&raw);
    let cell = grid
        .pixel_to_cld1(Pixel { row: 1, col: 2 }, Some(4200), &Uncorrected)
        .unwrap();
    let center = cell.center().unwrap();
    hash.update(cell.row.to_le_bytes());
    hash.update(cell.col.to_le_bytes());

    let mut count = MaskCount::default();
    for (sample, (row, col)) in raw
        .into_iter()
        .zip(rows.flat_map(|row| cols.clone().map(move |col| (row, col))))
    {
        let pixel = Pixel {
            row: row as u16,
            col: col as u16,
        };
        if grid.pixel_to_cld1(pixel, Some(4200), &Uncorrected) == Some(cell) {
            count
                .add(MaskProduct::GoesAcm.decode(sample).unwrap())
                .unwrap();
        }
    }
    let pixel = cloud_fields()
        .cld1_pixel(count.fraction().unwrap())
        .unwrap();
    assert_eq!(
        pixel,
        CldPixel {
            tcf: 250,
            top: 42,
            cls: 49,
            sq: 161
        }
    );
    let frame = Frame {
        header: Header {
            domain: 1,
            bucket: 1,
            run_init_unix: 0, // CLD1 frames carry no model run
            grid: Grid {
                lat0: center.lat,
                lon0: center.lon,
                dlat: 50_000,
                dlon: 50_000,
                nx: 1,
                ny: 1,
            },
        },
        inputs: vec![SourceInput {
            source_id: 1,
            valid_unix: 900,
            sha256: [7; 32],
        }],
        tiles: vec![Tile::from_fn(|r, c| {
            if (r, c) == (0, 0) {
                pixel
            } else {
                CldPixel::NO_COVERAGE
            }
        })],
        vectors: vec![Vector::MISSING],
    };
    let encoded = frame.encode().unwrap();
    assert_eq!(
        Frame::decode(&encoded.bytes, &encoded.head_sha256).unwrap(),
        frame
    );
    hash.update([pixel.tcf, pixel.top, pixel.cls, pixel.sq]);
    let digest = format!("{:x}", hash.finalize());
    assert_eq!(
        digest,
        "e53c1f9e4f72cceb3573f4a2cf3aa79d25793b6b416eea9e89047f90be6f05e3"
    );
}
