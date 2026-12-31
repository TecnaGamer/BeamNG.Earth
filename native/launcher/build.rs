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
    // The Overture release that this version of the app reads by itself.
    const PICK: &str = "../../server/overturepick.py";
    println!("cargo:rerun-if-changed={PICK}");
    let pick = fs::read_to_string(PICK).expect("the Overture release");
    let own = pick.lines().find_map(|l| l.strip_prefix("RELEASE = \"")?.strip_suffix('"'));
    println!("cargo:rustc-env=EARTH_OVERTURE_RELEASE={}", own.expect("RELEASE"));
    let target = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    manual_messages(&target);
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

/// Embed just the offline supervisor's messages. Preserve manifest order
/// and let the normal runtime catalog reader validate every translation.
#[cfg(feature = "cached-world")]
fn manual_messages(target: &std::path::Path) {
    use std::{fmt::Write, fs, path::Path};
    const KEYS: [&str; 6] = [
        "launcher.label.worldServer",
        "launcher.server.starting",
        "launcher.server.running",
        "launcher.server.runningAgain",
        "launcher.server.stopping",
        "launcher.game.manualStart",
    ];
    let dir = Path::new("../../mod/beamng_earth/ui/ui-vue/mods/beamngEarth/locales");
    println!("cargo:rerun-if-changed={}", dir.display());
    let raw = fs::read_to_string(dir.join("catalogs.json")).expect("missing locale manifest");
    let manifest: serde_json::Map<String, serde_json::Value> =
        serde_json::from_str(&raw).expect("invalid locale manifest");
    assert!(manifest.contains_key("en"));
    let mut table = String::from("match name {\n");
    writeln!(table, "\"catalogs.json\" => {raw:?},").unwrap();
    for tag in manifest.keys() {
        assert!(!tag.is_empty() && tag.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-'));
        let file = format!("{tag}.json");
        let path = dir.join(&file);
        assert!(
            path.is_file() && !path.is_symlink(),
            "missing catalog {file}"
        );
        let mut data: serde_json::Map<String, serde_json::Value> =
            serde_json::from_slice(&fs::read(path).unwrap()).expect("invalid catalog");
        data.retain(|key, _| KEYS.contains(&key.as_str()));
        if tag == "en" {
            assert!(KEYS
                .iter()
                .all(|&k| data.get(k).is_some_and(|v| v.is_string())));
        }
        let subset = serde_json::to_string(&data).unwrap();
        writeln!(table, "{file:?} => {subset:?},").unwrap();
    }
    table.push_str("_ => return None,\n}");
    fs::write(target.join("manual-catalogs.rs"), table).unwrap();
}
