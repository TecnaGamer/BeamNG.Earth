//! Extract only the z10 survey decisions from the release's z12 source map.
//! Keep the full decompressed table and its scratch buffers out of the app.
#[cfg(feature = "cached-world")]
fn main() {
    use sha2::{Digest, Sha256};
    use std::{collections::BTreeMap, env, fs, path::PathBuf};

    const SOURCE: &str = "../../server/data/class12.bin";
    const LENGTH: usize = 4096 * 4096 / 4;
    println!("cargo:rerun-if-changed={SOURCE}");
    let input = fs::read(SOURCE).expect("bundled Mapterhorn class map");
    let table = zstd::bulk::decompress(&input, LENGTH).expect("valid compressed class map");
    assert_eq!(table.len(), LENGTH);
    println!(
        "cargo:rustc-env=EARTH_CLASS12_SHA={:x}",
        Sha256::digest(&input)
    );
    let target = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let mut dictionary = BTreeMap::new();
    let mut indices = Vec::with_capacity(1024 * 16 * 2);
    let mut blocks = Vec::new();
    let mut rounds = Vec::with_capacity(1024);
    for y in 0..1024 {
        // dem.hole_px measures 600 m at the tile row's centre.
        let lat = libm::atan(libm::sinh(
            std::f64::consts::PI * (1. - 2. * (y as f64 + 0.5) / 1024.),
        ))
        .to_degrees();
        let px = 40075016.686 * libm::cos(lat.to_radians()) / 1024. / 512.;
        rounds.push((600. / px).round_ties_even().clamp(2., 24.) as u8);
        // The z12 centre is (4*x+2,4*y+2). Its class occupies bits
        // 4..5 of byte x in the packed z12 row. Identical 64-tile
        // strips share one 16-byte block, particularly over oceans.
        let start = (4 * y + 2) * 1024;
        for strip in table[start..start + 1024].as_chunks::<64>().0 {
            let mut block = [0u8; 16];
            for (i, &b) in strip.iter().enumerate() {
                block[i / 4] |= ((b >> 4) & 3) << (2 * (i % 4));
            }
            let index = dictionary.entry(block).or_insert_with(|| {
                let index = u16::try_from(blocks.len() / 16).unwrap();
                blocks.extend_from_slice(&block);
                index
            });
            indices.extend_from_slice(&index.to_le_bytes());
        }
    }
    fs::write(target.join("survey-index.bin"), indices).unwrap();
    fs::write(target.join("survey-blocks.bin"), blocks).unwrap();
    fs::write(target.join("survey-rounds.bin"), rounds).unwrap();
}

#[cfg(not(feature = "cached-world"))]
fn main() {
    println!("cargo:rerun-if-changed=build.rs");
}
