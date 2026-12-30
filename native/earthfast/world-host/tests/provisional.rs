//! Synthetic first join captured on dev 8c09ea1 with a constant 1500 m DEM.
//! The provisional path is enabled, with imagery, airports and masks off.
use earth_world::terrain::anchor::Anchor;
use earth_world_host::{
    elevation::mirror::terrain::Cache,
    world::{prepare, provisional::Terrain, revision::Session},
};
use sha2::{Digest, Sha256};
use std::{cell::Cell, fs, io, path::PathBuf};

struct Scratch(PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn cached_first_join_matches_the_servers_provisional_reply_and_game_files() {
    let root = std::env::temp_dir().join(format!("earth-first-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let _guard = Scratch(root.clone());
    let dir = root.join("game/temp/beamngEarth/SESSION");
    fs::create_dir_all(&dir).unwrap();
    let session = Session::new(&dir).unwrap();
    let pixels = earth_float_cache::pack(&vec![1500.; 512 * 512], 1).unwrap();
    for zoom in [10, 15] {
        let mid = 1 << (zoom - 1);
        for x in [mid - 1, mid] {
            let folder = root.join(format!("{zoom}/{x}"));
            fs::create_dir_all(&folder).unwrap();
            for y in [mid - 1, mid] {
                fs::write(folder.join(format!("{y}.f32z")), &pixels).unwrap();
            }
        }
    }
    let msg = serde_json::from_str(r#"{"requestId":7,"lat":0.0,"lon":0.0}"#).unwrap();
    let plan = prepare::parse(&msg, 128., None).unwrap();
    let anchor = Anchor::new(plan.lat, plan.lon, 64, 15, 1024.);
    let cache = Cache {
        root: &root,
        now: 0.,
        budget_mib: 4,
    };
    let block = cache
        .raw_block(&anchor, plan.center, 1., 1024, || false)
        .unwrap();
    let rev = session
        .publish_raw(1, plan.center, &block, || false)
        .unwrap();
    let terrain = Terrain::from_block(&plan, &block, 1., rev.heightmap, rev.ter).unwrap();
    let ready = terrain.reply(&plan, 1, None, Some(0)).unwrap();
    assert_eq!(
        ready.get(),
        r#"{"type":"anchor_ready","requestId":7,"anchorId":1,"lat":0.0,"lon":0.0,"groundZ":1500.0,"floorZ":null,"terrain":{"cx":0.0,"cy":0.0,"heightmap":"/temp/beamngEarth/SESSION/hm_1_0_0_0.png","size":1024,"squareSize":1.0,"zBase":1488.0,"maxHeight":64.0,"q":0.0009765625,"ter":"/temp/beamngEarth/SESSION/hm_1_0_0_0.ter"},"provisional":true,"koppen":0}"#
    );
    let ter = fs::read(&rev.paths[1]).unwrap();
    assert_eq!(ter.len(), 3145753);
    assert_eq!(
        format!("{:x}", Sha256::digest(&ter)),
        "f067a8d8f49254b9af9b673bd930a11b24248f40f4fe8ae0921218dc381f7bdf"
    );
    let mut reader = png::Decoder::new(fs::File::open(&rev.paths[0]).unwrap())
        .read_info()
        .unwrap();
    let mut north = vec![0; reader.output_buffer_size()];
    let info = reader.next_frame(&mut north).unwrap();
    assert_eq!((info.width, info.height), (1024, 1024));
    assert_eq!(info.color_type, png::ColorType::Grayscale);
    assert_eq!(info.bit_depth, png::BitDepth::Sixteen);
    for pair in north.as_chunks_mut::<2>().0 {
        pair.swap(0, 1);
    }
    assert_eq!(
        format!("{:x}", Sha256::digest(&north)),
        "6fcc42715d38fa303467b44fa469b11b9c1737825e9e0687597bca2183bd786c"
    );
    // Cancellation after the PNG is visible discards only this revision.
    let next = dir.join("hm_1_0_0_1.png");
    let calls = Cell::new(0);
    let stopped = session.publish_raw(1, plan.center, &block, || {
        calls.set(calls.get() + 1);
        calls.get() > 1024 && next.is_file()
    });
    assert!(matches!(stopped, Err(e) if e.kind()==io::ErrorKind::Interrupted));
    assert!(!next.exists());
    assert_eq!(fs::read_dir(&dir).unwrap().count(), 2);
    assert_eq!(
        fs::read_dir(root.join("beamngEarth_staging"))
            .unwrap()
            .count(),
        0
    );
    // A new allocator may not overwrite an old revision on restart.
    let collision = Session::new(&dir)
        .unwrap()
        .publish_raw(1, plan.center, &block, || false);
    assert!(matches!(collision, Err(e) if e.kind()==io::ErrorKind::AlreadyExists));
    assert_eq!(fs::read(&rev.paths[1]).unwrap(), ter);
}
