use super::*;
use crate::snowpack_inputs::{Method, Response};

const IMS: &[u8] = include_bytes!("../fixtures/ims2026060_1km_GIS_v1.3.tif.gz");
const GIBS: &[u8] = include_bytes!("../fixtures/gibs.png");
const COLORS: [(u32, u8); 4] = [(0, 10), (0xff_ffff, 70), (0x80_8080, 250), (0x0000ff, 239)];

#[test]
fn reads_ims_daily_file_and_checks_window() {
    let mut sizes = Vec::new();
    let rows = read_ims(20260301, IMS, &[(0, 1, 1, 3), (1, 1, 4, 4)], &mut |x| {
        sizes.push(x)
    })
    .unwrap();
    assert_eq!(rows[0].v, [1, 2, 3, 3, 2, 1]);
    assert_eq!(rows[1].at(1, 4), Some(0));
    assert_eq!(rows[1].at(1, 5), None);
    let key = ims_url(20260301).unwrap();
    assert!(key.ends_with("/2026/ims2026060_1km_GIS_v1.3.tif.gz"));
    assert!(ims_url(20240229).unwrap().contains("ims2024060"));
    assert!(ims_url(20260229).is_err());
    assert_eq!(sizes[0].bytes, IMS.len());
    assert_eq!(sizes[0].key, key);
    assert!(read_ims(20260301, &IMS[..60], &[(0, 0, 0, 0)], &mut |_| {}).is_err());
    assert!(read_ims(20260301, IMS, &[(1, 0, 0, 0)], &mut |_| {}).is_err());
    println!("IMS daily fixture {} B", IMS.len());
}

#[test]
fn gibs_selection_matches_clear_rule_and_uses_sorted_tile_keys() {
    let fixture = GibsTile::decode(GIBS, &COLORS).unwrap();
    assert_eq!(fixture, GibsTile::decode(GIBS, &COLORS).unwrap());
    assert_eq!(&fixture.values[..4], &[70, 10, 250, 239]);
    assert!(GibsTile::decode(GIBS, &COLORS[..1]).is_err());
    let mut bad = GIBS.to_vec();
    bad[19] ^= 1;
    assert!(GibsTile::decode(&bad, &COLORS).is_err());
    let mut keys = Vec::new();
    let result = gibs_clear_day(
        20260101,
        &[(0, PX), (0, 1), (0, 3), (0, 2), (0, 4)],
        |key| {
            keys.push(key);
            Ok((key.layer == 2).then(|| fixture.clone()))
        },
    )
    .unwrap()
    .unwrap();
    assert_eq!((result.day, result.layer), (20251231, 2));
    assert_eq!(
        result.obs,
        [
            snowobs::OBS_SNOW,
            snowobs::OBS_BARE,
            snowobs::OBS_NONE,
            snowobs::OBS_NONE,
            snowobs::OBS_BARE
        ]
    );
    assert!(keys[2]
        .url()
        .unwrap()
        .ends_with("/2025-12-31/500m/7/0/1.png"));
    assert_eq!(
        keys.iter().map(|k| (k.layer, k.col)).collect::<Vec<_>>(),
        [(1, 0), (2, 0), (2, 1)]
    );
    assert!(
        gibs_clear_day(20260101, &[(0, 0), (0, 2)], |_| Ok(Some(fixture.clone())))
            .unwrap()
            .is_none()
    );
    assert!(gibs_clear_day(20260101, &[(0, 1), (0, 1)], |_| panic!()).is_err());
    println!("GIBS tile fixture {} B", GIBS.len());
}

struct TileTransport;

impl Transport for TileTransport {
    fn send(&mut self, req: &Request) -> Result<Response, String> {
        assert!(req.url.ends_with("/2025-12-31/500m/7/0/0.png"));
        assert_eq!(req.method, Method::Get);
        assert_eq!(req.range, None);
        Ok(Response {
            status: 200,
            content_length: None,
            content_range: None,
            etag: None,
            body: GIBS.to_vec(),
        })
    }
}

#[test]
fn gibs_fetch_enforces_spacing_on_shared_lane() {
    use std::time::Instant;
    let key = GibsKey {
        day: 20251231,
        layer: 1,
        row: 0,
        col: 0,
    };
    let mut sizes = Vec::new();
    let started = Instant::now();
    let tile = fetch_gibs_tile(key, &mut TileTransport, &COLORS, &mut |size| {
        sizes.push(size)
    })
    .unwrap();
    assert!(started.elapsed() >= GIBS_GAP);
    assert_eq!(tile.unwrap().values[0], 70);
    assert_eq!(sizes[0].bytes, GIBS.len());
    assert_eq!(sizes[0].key, key.url().unwrap());
}
