//! Pack the z12 source map into a shared quadtree for fine and survey tiles.
//! Keep the full decompressed table and its scratch buffers out of the app.
#[cfg(feature = "cached-world")]
mod plant_index;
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
    // Each leaf stores four rows of four 2-bit classes. Repeated
    // subtrees share a four-element group of child indices. IDs follow
    // first occurrence in row-major order, independent of hash order.
    let mut leaves = Vec::new();
    let mut lookup = BTreeMap::new();
    let mut layer = Vec::with_capacity(1024 * 1024);
    for rows in table.as_chunks::<4096>().0 {
        for x in 0..1024 {
            let block: [u8; 4] = std::array::from_fn(|y| rows[1024 * y + x]);
            layer.push(*lookup.entry(block).or_insert_with(|| {
                let id = u16::try_from(leaves.len() / 4).expect("z12 leaf index overflow");
                leaves.extend_from_slice(&block);
                id
            }));
        }
    }
    let mut nodes = Vec::new();
    let mut groups = BTreeMap::new();
    let mut side = 1024;
    while side > 16 {
        let mut next = Vec::with_capacity(side * side / 4);
        for y in (0..side).step_by(2) {
            for x in (0..side).step_by(2) {
                let i = y * side + x;
                let children = [layer[i], layer[i + 1], layer[i + side], layer[i + side + 1]];
                next.push(*groups.entry(children).or_insert_with(|| {
                    let id = u16::try_from(nodes.len() / 8).expect("z12 node index overflow");
                    for child in children {
                        nodes.extend_from_slice(&child.to_le_bytes());
                    }
                    id
                }));
            }
        }
        side /= 2;
        layer = next;
    }
    let roots: Vec<u8> = layer.into_iter().flat_map(u16::to_le_bytes).collect();
    fs::write(target.join("class-roots.bin"), roots).unwrap();
    fs::write(target.join("class-nodes.bin"), nodes).unwrap();
    fs::write(target.join("class-leaves.bin"), leaves).unwrap();
    let mut rounds = Vec::with_capacity(1024);
    for y in 0..1024 {
        // dem.hole_px measures 600 m at the tile row's centre.
        let lat = libm::atan(libm::sinh(
            std::f64::consts::PI * (1. - 2. * (y as f64 + 0.5) / 1024.),
        ))
        .to_degrees();
        let px = 40075016.686 * libm::cos(lat.to_radians()) / 1024. / 512.;
        rounds.push((600. / px).round_ties_even().clamp(2., 24.) as u8);
    }
    fs::write(target.join("survey-rounds.bin"), rounds).unwrap();
    plant_index::build(&target);
}

#[cfg(not(feature = "cached-world"))]
fn main() {
    println!("cargo:rerun-if-changed=build.rs");
}
