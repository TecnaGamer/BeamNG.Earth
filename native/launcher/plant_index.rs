//! Build-only projection of server/powerplants.py's pinned ODbL index.
//! Read only the exact bundled file. Never use this for downloaded packs.
use flate2::read::DeflateDecoder;
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, fs, io::Read, path::Path};

const SOURCE: &str = "../../server/power_plants.npz";
const SHA: &str = "f195df68a52656338ef5ec21665a804eebc43fe7830cef92ee7e6d4852ae1fc2";

// numpy.savez_compressed uses ZIP64 local headers even for small arrays.
// Check the digest before interpreting any offsets or allocating columns.
fn columns(input: &[u8]) -> BTreeMap<&str, Vec<u8>> {
    assert_eq!(
        format!("{:x}", Sha256::digest(input)),
        SHA,
        "power plant index changed"
    );
    let mut files = input;
    let mut out = BTreeMap::new();
    while files.starts_with(b"PK\x03\x04") {
        assert_eq!(&files[6..10], &[0, 0, 8, 0]);
        let n = u16::from_le_bytes(files[26..28].try_into().unwrap()) as usize;
        let name = std::str::from_utf8(&files[30..30 + n])
            .unwrap()
            .strip_suffix(".npy")
            .unwrap();
        let extra = &files[30 + n..];
        assert_eq!(&extra[..4], &[1, 0, 16, 0]);
        let len = u64::from_le_bytes(extra[12..20].try_into().unwrap()) as usize;
        let (body, rest) = extra[20..].split_at(len);
        files = rest;
        if matches!(
            name,
            "p_lat"
                | "p_lon"
                | "p_fuel"
                | "p_state"
                | "p_mw"
                | "p_closed"
                | "p_osm"
                | "p_osm_type"
                | "p_name_off"
                | "names"
        ) {
            let mut data = Vec::new();
            DeflateDecoder::new(body).read_to_end(&mut data).unwrap();
            assert_eq!(&data[..8], b"\x93NUMPY\x01\x00");
            let header = u16::from_le_bytes(data[8..10].try_into().unwrap()) as usize;
            out.insert(name, data.split_off(10 + header));
        }
    }
    out
}

pub fn build(target: &Path) {
    println!("cargo:rerun-if-changed={SOURCE}");
    let bytes = fs::read(SOURCE).expect("bundled power plant index");
    let data = columns(&bytes);
    let mw = data["p_mw"].as_chunks::<4>().0;
    let offsets = data["p_name_off"].as_chunks::<4>().0;
    let mut rows: Vec<_> = (0..mw.len()).collect();
    // pp_box: descending raw MW, unknown last, ties in input order.
    let rank = |i: usize| {
        let v = f32::from_le_bytes(mw[i]);
        if v.is_nan() {
            f32::NEG_INFINITY
        } else {
            v
        }
    };
    rows.sort_by(|&a, &b| rank(b).partial_cmp(&rank(a)).unwrap());
    let names = &data["names"];
    let mut pool = String::new();
    let mut index = Vec::new();
    for i in rows {
        // 32 bytes, little endian. Store names in rank order with
        // both offsets so filtered rows can be skipped independently.
        for (column, width) in [("p_lat", 4), ("p_lon", 4), ("p_osm", 8)] {
            index.extend_from_slice(&data[column][i * width..(i + 1) * width]);
        }
        // Two names end in truncated UTF-8. Decode separately, as name() does.
        let offset = |j: usize| u32::from_le_bytes(offsets[j]) as usize;
        index.extend_from_slice(&(pool.len() as u32).to_le_bytes());
        pool.push_str(&String::from_utf8_lossy(&names[offset(i)..offset(i + 1)]));
        index.extend_from_slice(&(pool.len() as u32).to_le_bytes());
        let power = rank(i);
        let rounded = if power.is_finite() {
            assert!((0.0..=32767.0).contains(&power));
            power.round_ties_even() as i16
        } else {
            -1
        };
        index.extend_from_slice(&rounded.to_le_bytes());
        index.extend_from_slice(&data["p_closed"][2 * i..2 * i + 2]);
        index.push(b"CNGOBT"[data["p_fuel"][i] as usize]);
        index.push(b"nwr"[data["p_osm_type"][i] as usize]);
        index.push(data["p_state"][i]);
        index.push(0);
    }
    fs::write(target.join("plant-index.bin"), index).unwrap();
    fs::write(target.join("plant-names.txt"), pool).unwrap();
}
