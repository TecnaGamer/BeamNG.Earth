//! Offline compatibility from eight compressed mirror files to game terrain.
use earth_world::terrain::resident::Error;
use earth_world::terrain::{anchor::Anchor, Terrain};
use earth_world_host::elevation::mirror::{terrain::Cache, Window};
use sha2::{Digest, Sha256};
use std::{fs, path::Path};

fn layer(root: &Path, zoom: u32) -> Window {
    let west = (1_i64 << (zoom - 1)) - 1;
    let mut keys = Vec::new();
    for i in 0..4 {
        let (dx, dy) = (i % 2, i / 2);
        let (x, y) = (west + dx, west + dy);
        let dir = root.join(zoom.to_string()).join(x.to_string());
        fs::create_dir_all(&dir).unwrap();
        let pixels: Vec<_> = (0..512 * 512)
            .map(|j| {
                let col = j % 512 + 512 * dx;
                let row = j / 512 + 512 * dy;
                350. + (col * 3 - row * 5 + row * col % 71) as f32 / 16.
            })
            .collect();
        let body = earth_float_cache::pack(&pixels, 1).unwrap();
        fs::write(dir.join(format!("{y}.f32z")), body).unwrap();
        keys.push((x, y));
    }
    Window::pinned(root, zoom, keys, 4, 0.).unwrap()
}

#[test]
fn cached_survey_quantization_and_v9_bytes_match_dev() {
    let root = std::env::temp_dir().join(format!("earth-cached-terrain-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let anchor = Anchor::new(0., 0., 32, 15, 256.);
    let survey = layer(&root, 10);
    let q = anchor.quantum(|| survey.tiles(), || false).unwrap();
    drop(survey);
    assert_eq!(
        anchor
            .quantum(|| panic!("survey repeated"), || false)
            .unwrap(),
        q
    );
    let block = layer(&root, anchor.zooms().levels[0])
        .tiles()
        .unwrap()
        .block(anchor.frame(), (0., 0.), 1., 256, q, || false)
        .unwrap();
    // No cell list supplied. A budget of four is enough for both
    // resolutions only if the survey's tiles are released first.
    let cache = Cache {
        root: &root,
        now: 0.,
        budget_mib: 4,
    };
    let fresh = Anchor::new(0., 0., 32, 15, 256.);
    let read = |cache: &Cache| cache.raw_block(&fresh, (0., 0.), 1., 256, || false);
    assert!(matches!(
        cache.raw_block(&fresh, (0., 0.), 1., 256, || true),
        Err(Error::Cancelled)
    ));
    assert!(matches!(
        read(&Cache {
            budget_mib: 3,
            ..cache
        }),
        Err(Error::InvalidGrid)
    ));
    let discovered = read(&cache).unwrap();
    assert_eq!(discovered.samples(), block.samples());
    assert_eq!(discovered.base, block.base);
    assert_eq!(discovered.q, block.q);
    fs::remove_dir_all(root.join("10")).unwrap();
    // No survey pixels or fine pixels can leak into the next job.
    assert_eq!(read(&cache).unwrap().samples(), block.samples());
    fs::remove_dir_all(&root).unwrap();
    assert!(matches!(read(&cache), Err(Error::Missing { zoom: 15, .. })));

    // Captured on dev b648dc3 with survey_q, grid_u, block_params,
    // block_quantize and write_ter. All six values precede the file bytes.
    let mut bytes = Vec::new();
    for value in [q, block.q, block.base, block.max_height, block.lo, block.hi] {
        bytes.extend(value.to_le_bytes());
    }
    Terrain::new(&block, None::<[[u8; 1]; 1]>, &["earth".to_string()], None)
        .unwrap()
        .write(&mut bytes)
        .unwrap();
    assert_eq!(bytes.len(), 196671);
    assert_eq!(
        format!("{:x}", Sha256::digest(&bytes)),
        "2c4e9ed37c408e45672c511453fb489f886416ec88492815440272a64bd2d371"
    );
}
