use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

use ed25519_dalek::{Signature, Signer, SigningKey};
use flate2::{write::GzEncoder, Compression};
use serde_json::Value;
use sha2::{Digest, Sha256};
use zeroize::Zeroizing;
use zstd::zstd_safe::{find_frame_compressed_size, get_frame_content_size};

use super::*;

fn put16(buf: &mut [u8], offset: usize, n: u16) {
    buf[offset..offset + 2].copy_from_slice(&n.to_be_bytes());
}

fn put32(buf: &mut [u8], offset: usize, n: u32) {
    buf[offset..offset + 4].copy_from_slice(&n.to_be_bytes());
}

fn section(n: u8, len: u32) -> Vec<u8> {
    let mut buf = vec![0; len as usize];
    put32(&mut buf, 0, len);
    buf[4] = n;
    buf
}

fn gzip(message: &[u8]) -> Vec<u8> {
    let mut writer = GzEncoder::new(Vec::new(), Compression::fast());
    writer.write_all(message).unwrap();
    writer.finish().unwrap()
}

fn message(
    product: Product,
    minute: u8,
    width: u32,
    height: u32,
    data: impl Fn(u32, u32) -> u16,
) -> Vec<u8> {
    let mut png = Vec::new();
    let depth = if product == Product::Reflectivity {
        png::BitDepth::Sixteen
    } else {
        png::BitDepth::Eight
    };
    let mut encoder = png::Encoder::new(&mut png, width, height);
    encoder.set_color(png::ColorType::Grayscale);
    encoder.set_depth(depth);
    let mut image = Vec::new();
    for y in 0..height {
        for x in 0..width {
            let sample = data(y, x);
            if depth == png::BitDepth::Sixteen {
                image.extend(sample.to_be_bytes());
            } else {
                image.push(sample as u8);
            }
        }
    }
    encoder
        .write_header()
        .unwrap()
        .write_image_data(&image)
        .unwrap();

    let mut id = section(1, 21);
    put16(&mut id, 5, 161);
    put16(&mut id, 12, 2026);
    id[14..19].copy_from_slice(&[12, 1, 0, minute, 0]);
    let mut grid = section(3, 72);
    put32(&mut grid, 6, width * height);
    put32(&mut grid, 30, width);
    put32(&mut grid, 34, height);
    put32(&mut grid, 46, 54_995_000);
    put32(&mut grid, 50, 230_005_000);
    put32(&mut grid, 55, 54_995_000 - (height - 1) * 10_000);
    put32(&mut grid, 59, 230_005_000 + (width - 1) * 10_000);
    put32(&mut grid, 63, 10_000);
    put32(&mut grid, 67, 10_000);

    let mut definition = section(4, 34);
    let (category, param, reference) = match product {
        Product::Reflectivity => (10, 0, 0xc479_c000), // -999
        Product::EchoTop18 => (3, 44, 0xc040_0000),    // -3
        Product::PrecipFlag => (6, 0, 0xc040_0000),    // -3
    };
    definition[9..11].copy_from_slice(&[category, param]);
    definition[17] = 13;

    let mut representation = section(5, 21);
    put32(&mut representation, 5, width * height);
    put16(&mut representation, 9, 41);
    put32(&mut representation, 11, reference);
    representation[19] = depth as u8;
    let mut data = section(7, 5);
    put32(&mut data, 0, 5 + png.len() as u32);
    data.extend(png);
    let mut message = b"GRIB\0\0\xd1\x02\0\0\0\0\0\0\0\0".to_vec();
    for bytes in [
        &id[..],
        &grid,
        &definition,
        &representation,
        &[0, 0, 0, 6, 6, 255],
        &data,
        b"7777",
    ] {
        message.extend(bytes);
    }
    let len = message.len() as u64;
    message[8..16].copy_from_slice(&len.to_be_bytes());
    message
}

fn sample_message() -> Vec<u8> {
    message(Product::Reflectivity, 0, 2, 2, |_, _| 900)
}

fn conus_message(product: Product, minute: u8, data: impl Fn(u32, u32) -> u16) -> Vec<u8> {
    message(product, minute, 7000, 3500, |y, x| {
        if y < 128 && x < 128 {
            data(y, x)
        } else {
            0
        }
    })
}

fn decode_error(grib: &[u8], expected: &str) {
    let err = decode_gzip(&gzip(grib)).unwrap_err().to_string();
    assert!(err.contains(expected), "expected {expected:?} in {err:?}");
}

#[test]
fn truncated_grib_and_gzip() {
    let valid = sample_message();
    for n in 0..valid.len() {
        assert!(
            decode_gzip(&gzip(&valid[..n])).is_err(),
            "accepted prefix length {n}"
        );
    }
    let mut compressed = gzip(&valid);
    compressed.pop();
    assert!(decode_gzip(&compressed).is_err());
    let mut compressed = gzip(&valid);
    compressed.extend(gzip(&valid));
    assert!(decode_gzip(&compressed)
        .unwrap_err()
        .to_string()
        .contains("one gzip member"));
}

#[test]
fn bad_section_lengths() {
    for (off, len, number) in [
        (16, 20, 1),
        (37, 0, 3),
        (109, 8, 4),
        (143, 10, 5),
        (164, 5, 6),
        (170, u32::MAX, 7),
    ] {
        let mut grib = sample_message();
        put32(&mut grib, off, len);
        decode_error(&grib, &format!("section {number} length"));
    }
}

#[test]
fn unsupported_templates_and_bitmap() {
    for (off, expected) in [
        (37 + 13, "3.0"),
        (109 + 8, "4.0"),
        (143 + 10, "5.41"),
        (164 + 5, "bitmap"),
    ] {
        let mut grib = sample_message();
        grib[off] ^= 1;
        decode_error(&grib, expected);
    }
}

#[test]
fn giant_grid_and_png() {
    let mut grib = sample_message();
    put32(&mut grib, 37 + 30, u32::MAX);
    decode_error(&grib, "grid dimensions");

    let mut grib = sample_message();
    put32(&mut grib, 175 + 16, u32::MAX);
    decode_error(&grib, "section 3 dimensions");
}

#[test]
fn rejects_png_scanline_bomb() {
    let grib = sample_message();
    let mut oversized = flate2::write::ZlibEncoder::new(Vec::new(), Compression::fast());
    oversized.write_all(&[0; 32768]).unwrap();
    let oversized = oversized.finish().unwrap();
    let mut grib = grib[..175 + 33].to_vec();
    grib.extend((oversized.len() as u32).to_be_bytes());
    grib.extend(b"IDAT");
    grib.extend(oversized);
    grib.extend([0; 4]);
    grib.extend(b"\0\0\0\0IEND\0\0\0\0");
    grib.extend(b"7777");
    let len = grib.len() as u64;
    grib[8..16].copy_from_slice(&len.to_be_bytes());
    put32(&mut grib, 170, len as u32 - 174);
    decode_error(&grib, "scanline inflate limit");
}

#[test]
fn integer_scale_and_rounding() {
    let raw = message(Product::Reflectivity, 0, 7, 1, |_, x| x as u16);
    let mut grib = decode_gzip(&gzip(&raw)).unwrap();
    grib.meta.packing.reference = 0x4098_0000; // 4.75
    grib.meta.packing.binary = -2;
    assert_eq!(
        quantize(&grib).unwrap().pixels(),
        [0, 74, 75, 75, 76, 76, 77]
    );

    let raw = message(Product::Reflectivity, 0, 4, 1, |_, x| {
        [0, 900, 1004, 1100][x as usize]
    });
    let mut grib = decode_gzip(&gzip(&raw)).unwrap();
    assert_eq!(quantize(&grib).unwrap().pixels(), [255, 0, 74, 254]);
    grib.meta.packing.reference = 0x7f80_0000;
    assert!(quantize(&grib).unwrap_err().to_string().contains("finite"));
    grib.meta.packing.reference = 1;
    assert!(quantize(&grib).unwrap_err().to_string().contains("i128"));

    let raw = message(Product::EchoTop18, 0, 4, 1, |_, x| {
        [0, 2, 4, 40][x as usize]
    });
    let mut grib = decode_gzip(&gzip(&raw)).unwrap();
    assert_eq!(quantize(&grib).unwrap().pixels(), [255, 0, 10, 250]);
    grib.meta.packing.decimal = -1;
    assert_eq!(quantize(&grib).unwrap().pixels(), [255, 255, 100, 250]);

    let raw = message(Product::Reflectivity, 0, 5, 1, |_, x| {
        [0, 900, 996, 998, 999][x as usize]
    });
    let mut grib = decode_gzip(&gzip(&raw)).unwrap();
    grib.meta.product = Product::EchoTop18;
    // -999, -99, -3, -1, and 0, respectively.
    assert_eq!(quantize(&grib).unwrap().pixels(), [255, 255, 255, 0, 0]);

    let raw = message(Product::PrecipFlag, 0, 10, 1, |_, x| {
        [0, 3, 4, 6, 9, 10, 13, 94, 99, 16][x as usize]
    });
    let grib = decode_gzip(&gzip(&raw)).unwrap();
    let result = quantize(&grib).unwrap();
    assert_eq!(result.pixels(), [255, 0, 1, 2, 3, 4, 5, 5, 3, 255]);
    assert_eq!(result.unknown_flags, 1);
}

fn le32(bytes: &[u8]) -> usize {
    u32::from_le_bytes(bytes[..4].try_into().unwrap()) as usize
}

fn inflate(bytes: &[u8], size: usize) -> Vec<u8> {
    assert_eq!(find_frame_compressed_size(bytes), Ok(bytes.len()));
    assert_eq!(get_frame_content_size(bytes).unwrap(), Some(size as u64));
    assert_eq!(bytes[4] & 0b111, 0); // No dictionary id or checksum.
    zstd::bulk::decompress(bytes, size).unwrap()
}

#[test]
fn frame_blocks_padding_and_product_records() {
    let generators: [(Product, fn(u32, u32) -> u16); 3] = [
        (Product::PrecipFlag, |_, _| 3),
        (
            Product::Reflectivity,
            (|row, col| match col {
                0..=63 => 0,
                64..=127 => 900,
                128..=191 if row == 0 => 1040,
                192 if row == 0 => 1100,
                _ => 900,
            }) as fn(u32, u32) -> u16,
        ),
        (Product::EchoTop18, |_, _| 2),
    ];
    let inputs = generators.map(|(product, f)| {
        quantize(&decode_gzip(&gzip(&message(product, 0, 193, 3, f))).unwrap()).unwrap()
    });
    let bucket = inputs[0].meta.valid_unix / u32::from(BUCKET_S);
    let frame = encode_frame(Domain::Conus, bucket, &inputs, None).unwrap();
    let bytes = &frame.bytes;
    assert_eq!(
        &bytes[..16],
        b"BNRF\x01\x01\x80\0\x01\x05\x07\x40\x80\x13\x78\0"
    );
    assert_eq!(le32(&bytes[16..]), bucket as usize);
    assert_eq!(le32(&bytes[64..]), 65);
    assert_eq!(bytes[68], 254);
    assert_eq!(&bytes[69..128], &[0; 59]);
    assert_eq!(bytes[48], 3);
    assert_eq!(&bytes[49..52], &[0; 3]);
    let table_start = 128 + 3 * 40;
    for (idx, input) in [&inputs[1], &inputs[2], &inputs[0]].into_iter().enumerate() {
        let entry = &bytes[128 + 40 * idx..];
        assert_eq!(&entry[..4], &[idx as u8 + 1, 0, 0, 0]);
        assert_eq!(le32(&entry[4..]), input.meta.valid_unix as usize);
        assert_eq!(entry[8..40], input.sha256);
    }
    assert_eq!(frame.head_len, table_start + le32(&bytes[56..]));
    assert_eq!(
        frame.head_sha256,
        <[u8; 32]>::from(Sha256::digest(&bytes[..frame.head_len]))
    );
    let table = inflate(&bytes[table_start..frame.head_len], le32(&bytes[52..]));
    assert_eq!(&table[128..], &[128; 4]);
    assert_eq!(&table[8..16], &[0, 1, 0, 0, 0, 0, 0, 0]);
    assert_eq!(&table[40..48], &[0, 2, 1, 255, 0, 0, 0, 0]);
    assert_eq!(&table[..8], &[0; 8]);
    assert_eq!(&table[32..40], &[0; 8]);
    let mut data = &bytes[frame.head_len..];
    let mut offset = 0;
    for index in 2..4 {
        let entry = &table[index * 32..];
        assert_eq!(le32(entry), offset);
        let len = le32(&entry[4..]);
        let stored = &data[..len];
        assert_eq!(entry[16..32], Sha256::digest(stored)[..16]);
        let block = inflate(stored, 20_480);
        if index == 3 {
            let pixel = |i| {
                [
                    block[i],
                    block[4096 + i],
                    block[8192 + i],
                    block[12288 + i],
                    block[16384 + i],
                ]
            };
            assert_eq!(pixel(0usize), [254, 0, 0, 1, 255]);
            assert_eq!(pixel(1), [255, 255, 255, 0, 0]);
            assert_eq!(pixel(64), [0, 0, 0, 1, 255]);
            assert_eq!(pixel(192), [255, 255, 255, 0, 0]);
        }
        data = &data[len..];
        offset += len;
    }
    assert!(data.is_empty());
    assert_eq!(offset, le32(&bytes[60..]));
}

fn raw_envelope(bytes: &[u8], magic: &[u8; 4], key: Option<&SigningKey>) -> Vec<u8> {
    assert_eq!(&bytes[..4], magic);
    assert_eq!(&bytes[4..8], &[1, 0, 0, 0]);
    let raw = inflate(&bytes[76..], le32(&bytes[72..]));
    if let Some(key) = key {
        let msg = [&bytes[..5], &raw].concat();
        let sig = Signature::from_slice(&bytes[8..72]).unwrap();
        key.verifying_key().verify_strict(&msg, &sig).unwrap();
        let other_magic = if magic == b"BNRS" { b"BNRI" } else { b"BNRS" };
        let wrong = [&other_magic[..], &msg[4..]].concat();
        assert!(key.verifying_key().verify_strict(&wrong, &sig).is_err());
    } else {
        assert_eq!(&bytes[8..72], &[0; 64]);
    }
    raw
}

fn radar_hashes(root: &Path) -> Vec<(String, String)> {
    let mut pending = vec![root.to_path_buf()];
    let mut paths = Vec::new();
    while let Some(dir) = pending.pop() {
        for entry in fs::read_dir(dir).unwrap() {
            let entry = entry.unwrap();
            let kind = entry.file_type().unwrap();
            let path = entry.path();
            if kind.is_dir() {
                pending.push(path);
                continue;
            }
            assert!(kind.is_file());
            let name = path
                .strip_prefix(root)
                .unwrap()
                .iter()
                .map(|part| part.to_str().unwrap())
                .collect::<Vec<_>>()
                .join("/");
            paths.push((name, path));
        }
    }
    paths.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    paths
        .into_iter()
        .map(|(name, path)| (name, hash(&fs::read(path).unwrap())))
        .collect()
}

// SHA-256 of the complete unsigned CONUS replay, sorted by path under radar/.
const GOLDEN: &[(&str, &str)] = &[
    (
        "README.txt",
        "b3a7ce0b670273588e386413b0d22177f5b5cd19ce5b798ed030a283a0dc4f56",
    ),
    (
        "r1/conus/f/14967360.c47acaef9a30faefa2ee7485d5df3450b3bcac727ea1e7d8e045dd07a6be758e",
        "8cb6f6f47ee70ba67c9ddee7cc7a767642be09b3c322a1e6cd8cae48a82f869b",
    ),
    (
        "r1/conus/f/14967361.f4bae55e134bdf237497c3818d05854371f8dbda2ed075639493899f46039f9c",
        "d32306963ed6b56eeb77ff200802ffa804dc3a7c64d401ba6c90494e080d2170",
    ),
    (
        "r1/conus/latest",
        "692d6d5230ad1407400b63ccc283dfaaae965702541b968ad307d76fcd8101c1",
    ),
    (
        "r1/sources",
        "b40d404ded4bc910360690c7da795a0eed58e701f79161b8a6f1d390b4aaaa8d",
    ),
];

#[test]
fn replay_refuses_unpinned_and_mismatched_grids() {
    let root = tempfile::tempdir().unwrap();
    let output = root.path().join("output");
    fs::write(root.path().join("wrong.grib2.gz"), gzip(&sample_message())).unwrap();
    assert!(replay(root.path(), &output, Domain::Conus, None)
        .unwrap_err()
        .to_string()
        .contains("does not match the pinned conus grid"));
    for domain in [Domain::Alaska, Domain::Hawaii, Domain::Carib, Domain::Guam] {
        assert!(replay(root.path(), &output, domain, None)
            .unwrap_err()
            .to_string()
            .contains(&format!("no pinned MRMS grid for domain {}", domain.id())));
    }
    assert!(!output.exists());
}

#[test]
fn replay_signed_and_unsigned_with_adjacent_motion() {
    let root = tempfile::tempdir().unwrap();
    let input = root.path().join("inputs");
    let out_a = root.path().join("unsigned");
    let out_b = root.path().join("signed-a");
    let out_c = root.path().join("signed-b");
    fs::create_dir(&input).unwrap();
    let first = conus_message(Product::Reflectivity, 0, |y, x| {
        if (24..64).contains(&y) && (24..64).contains(&x) {
            1049
        } else {
            900
        }
    });
    let second = conus_message(Product::Reflectivity, 2, |y, x| {
        if (20..60).contains(&y) && (32..72).contains(&x) {
            1049
        } else {
            900
        }
    });
    let second_gz = gzip(&second);
    let first_gz = gzip(&first);
    fs::write(input.join("00.grib2.gz"), &first_gz).unwrap();
    fs::write(input.join("02-a.grib2.gz"), &second_gz).unwrap();
    let mut early = conus_message(Product::Reflectivity, 0, |_, _| 900);
    early[16 + 18] = 1;
    fs::write(input.join("00-a.grib2.gz"), gzip(&early)).unwrap();
    early[16 + 17] = 2;
    early[16 + 18] = 0;
    fs::write(input.join("02-z.grib2.gz"), gzip(&early)).unwrap(); // Equal time loses the filename tie.
    fs::write(input.join("00-z.grib2.gz"), &first_gz).unwrap();
    let mut late = first;
    late[16 + 18] = 30;
    let late_gz = gzip(&late);
    fs::write(input.join("00-late.grib2.gz"), &late_gz).unwrap();
    let top_path = input.join("02-top.grib2.gz");
    fs::write(
        &top_path,
        gzip(&message(Product::EchoTop18, 2, 127, 128, |_, _| 2)),
    )
    .unwrap();
    assert!(replay(&input, &out_a, Domain::Conus, None)
        .unwrap_err()
        .to_string()
        .contains("does not match the pinned conus grid"));
    assert!(!out_a.exists());
    fs::write(
        top_path,
        gzip(&conus_message(Product::EchoTop18, 2, |y, x| {
            if (y, x) == (20, 32) {
                0
            } else {
                2
            }
        })),
    )
    .unwrap();
    fs::write(
        input.join("02-kind.grib2.gz"),
        gzip(&conus_message(Product::PrecipFlag, 2, |_, _| 3)),
    )
    .unwrap();

    let mut seed = Zeroizing::new([0; 32]);
    getrandom::getrandom(&mut *seed).unwrap();
    let key = SigningKey::from_bytes(&seed);
    let sign = |msg: &[u8]| key.sign(msg).to_bytes();
    let public = key.verifying_key();
    let signed = Some((&public, &sign as &EnvelopeSigner<'_>));
    for (dir, signing) in [(&out_a, None), (&out_b, signed), (&out_c, signed)] {
        let stats = replay(&input, dir, Domain::Conus, signing).unwrap();
        assert_eq!(stats.frames, 2);
        assert_eq!(stats.max_echo_pixels, 1600);
    }
    assert!(replay(&input, &out_a, Domain::Conus, None).is_err());
    let r1 = |dir: &PathBuf, key_path: &str| {
        fs::read(dir.join("radar").join("r1").join(key_path)).unwrap()
    };
    let la = r1(&out_a, "conus/latest");
    let lb = r1(&out_b, "conus/latest");
    assert_eq!(lb, r1(&out_c, "conus/latest"));
    let raw = raw_envelope(&lb, b"BNRI", Some(&key));
    assert_eq!(raw, raw_envelope(&la, b"BNRI", None));
    let index: Value = serde_json::from_slice(&raw).unwrap();
    assert_eq!(raw, index.to_string().as_bytes());
    let sources = r1(&out_b, "sources");
    assert_eq!(sources, r1(&out_c, "sources"));
    let raw = raw_envelope(&sources, b"BNRS", Some(&key));
    assert_eq!(hash(&raw), index["sources"]);
    assert_eq!(raw, raw_envelope(&r1(&out_a, "sources"), b"BNRS", None));
    let source: Value = serde_json::from_slice(&raw).unwrap();
    assert_eq!(source["domains"][0]["grid"]["ny"], 3500);
    assert_eq!(source["domains"][0]["num"], 1);
    let frames = index["frames"].as_array().unwrap();
    assert_eq!(frames.len(), 2);
    assert_eq!(
        index["generated"],
        (frames[1]["b"].as_u64().unwrap() + 1) * 120
    );
    for (i, entry) in frames.iter().enumerate() {
        let h = entry["h"].as_str().unwrap();
        let path = format!("conus/f/{}.{h}", entry["b"]);
        let frame = r1(&out_a, &path);
        assert_eq!(frame, r1(&out_b, &path));
        assert_eq!(frame, r1(&out_c, &path));
        let head = entry["n"].as_u64().unwrap() as usize;
        assert_eq!(frame.len(), entry["z"].as_u64().unwrap() as usize);
        assert_eq!(hash(&frame[..head]), h);
        assert_eq!(le32(&frame[64..]), 1600);
        let table = inflate(
            &frame[128 + usize::from(frame[48]) * 40..head],
            le32(&frame[52..]),
        );
        let block_entries = 7000usize.div_ceil(64) * 3500usize.div_ceil(64) * 32;
        let motion = &table[block_entries..];
        assert!(motion[2..].iter().all(|byte| *byte == 128));
        if i == 0 {
            assert_eq!(&motion[..2], &[128, 128]);
            assert_eq!(frame[10], 1);
            assert_eq!(&frame[136..168], Sha256::digest(&late_gz).as_slice());
        } else {
            assert_eq!(&motion[..2], &[8, 252]); // East 8 and north 4.
            assert_eq!(frame[10], 7);
            assert_eq!(&frame[136..168], Sha256::digest(&second_gz).as_slice());
            let block = inflate(&frame[head..head + le32(&table[4..])], 20_480);
            let echo_with_unknown_top = 20 * 64 + 32;
            assert_eq!(block[echo_with_unknown_top], 164);
            assert_eq!(block[4096 + echo_with_unknown_top], 255);
            assert_eq!(block[4096 + echo_with_unknown_top + 1], 0);
        }
    }
    let hashes = radar_hashes(&out_a.join("radar"));
    let actual: Vec<_> = hashes
        .iter()
        .map(|(path, hash)| (path.as_str(), hash.as_str()))
        .collect();
    assert_eq!(actual, GOLDEN);
}

#[test]
fn replay_rejects_invalid_signatures_before_publication() {
    let root = tempfile::tempdir().unwrap();
    let key = SigningKey::from_bytes(&[0x41; 32]);
    let other_key = SigningKey::from_bytes(&[0x42; 32]);
    fs::write(
        root.path().join("conus.grib2.gz"),
        gzip(&conus_message(Product::Reflectivity, 0, |_, _| 0)),
    )
    .unwrap();
    for magic in [b"BNRS", b"BNRI"] {
        let signer = |message: &[u8]| {
            if message.starts_with(magic) {
                &other_key
            } else {
                &key
            }
            .sign(message)
            .to_bytes()
        };
        let output = root.path().join("output");
        let err = replay(
            root.path(),
            &output,
            Domain::Conus,
            Some((&key.verifying_key(), &signer)),
        )
        .unwrap_err();
        assert!(err.to_string().contains("failed strict verification"));
        assert!(!output.join("radar").exists());
        assert_eq!(fs::read_dir(output).unwrap().count(), 0);
    }
}

fn hash(bytes: &[u8]) -> String {
    hex(&Sha256::digest(bytes))
}

fn noaa_fixtures() -> PathBuf {
    std::env::var_os("WXRELAY_FIXTURES").map_or_else(
        || PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../s2/fixtures"),
        PathBuf::from,
    )
}

#[test]
fn noaa_fixture_reference_and_missing_value_witness() {
    let directory = noaa_fixtures();
    // Reference dump from independent Python section walking, Pillow PNG
    // decoding and NumPy sample counting. Hashes cover every packed pixel.
    let cases = [
        (
            Product::Reflectivity,
            "MergedReflectivityQCComposite_00.50_20261201-000040",
            "5a33a7a6f00000186d6d9887ba0bd1ed16e033fdbe71ea721b329c8a790c3976",
            40,
            1_393_526,
            14_493_989,
        ),
        (
            Product::Reflectivity,
            "MergedReflectivityQCComposite_00.50_20261201-005038",
            "6362b11c8200321be3984641ffb21bff6bd0c86126cd615327a5d73c47933941",
            3038,
            1_259_392,
            14_613_229,
        ),
        (
            Product::Reflectivity,
            "MergedReflectivityQCComposite_00.50_20261201-014034",
            "ea4e34f6d2a634fe16f7106d0df0542b30471cf15735084d92dcdc4283e8b88c",
            6034,
            1_135_834,
            14_738_578,
        ),
        (
            Product::Reflectivity,
            "MergedReflectivityQCComposite_00.50_20261201-023039",
            "2ed39e7dd542f9df8d28c98a9f5e705701ef33481bb6f3aad53e51c233c80c5a",
            9039,
            1_111_052,
            14_747_974,
        ),
        (
            Product::Reflectivity,
            "MergedReflectivityQCComposite_00.50_20261201-032038",
            "cd8c424c94bc4f9ecdd77dc72ad77bddeab4114148e0588fbfef7aef038f2fbc",
            12038,
            1_094_065,
            14_694_441,
        ),
        (
            Product::EchoTop18,
            "EchoTop_18_00.50_20261201-000238",
            "77376866da8a418d41535669ae771788c896776d6cef85b726e4432861b2795c",
            158,
            0,
            0,
        ),
        (
            Product::PrecipFlag,
            "PrecipFlag_00.00_20261201-000200",
            "4b115cf2e4a248fc54dcba5c4a030b4609517b6f5d87da4f917431cf46ed915a",
            120,
            0,
            0,
        ),
    ];
    let mut checked = 0;
    for (product, stem, packed_hash, seconds, echoes, no_echo) in cases {
        let path = directory.join(format!("MRMS_{stem}.grib2.gz"));
        let download = match fs::read(&path) {
            Ok(bytes) => bytes,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                eprintln!(
                    "SKIP MRMS reference: fixture is absent at {}",
                    path.display()
                );
                continue;
            }
            Err(e) => panic!("{}: {e}", path.display()),
        };
        let grib = decode_gzip(&download).unwrap_or_else(|error| panic!("{stem}: {error}"));
        assert_eq!(
            grib.grid(),
            Grid {
                lat0: 54_995_000,
                lon0: -129_995_000,
                dlat: 10_000,
                dlon: 10_000,
                nx: 7000,
                ny: 3500
            }
        );
        assert_eq!(grib.product(), product, "{stem}");
        assert_eq!(grib.valid_unix(), 1_796_083_200 + seconds);
        assert_eq!(hash(grib.packed_samples()), packed_hash, "{stem}");
        checked += 1;
        let field = quantize(&grib).unwrap();
        assert_eq!(field.unknown_flags, 0, "{stem}");
        let expected_unknown = match product {
            Product::EchoTop18 => Some(8_227_860),
            Product::PrecipFlag => Some(8_313_611),
            Product::Reflectivity => None,
        };
        if let Some(expected) = expected_unknown {
            let unknown = field.pixels().iter().filter(|&&code| code == 255).count();
            assert_eq!(unknown, expected, "{stem}");
            eprintln!(
                "MRMS {stem}: {unknown} quantised 255s, {} unknown_flags",
                field.unknown_flags
            );
            continue;
        }
        let samples = grib.packed_samples();
        let mut observed_echo = 0;
        let mut observed_no_echo = 0;
        let mut observed_no_coverage = 0;
        for (pair, &code) in samples.chunks_exact(2).zip(field.pixels()) {
            let sample = u16::from_be_bytes([pair[0], pair[1]]);
            observed_echo += usize::from((74..=254).contains(&code));
            observed_no_echo += usize::from(sample == 9000);
            observed_no_coverage += usize::from(sample == 0);
            assert_eq!(sample == 0, code == 255); // (R + 0) / 10 = -999
            if sample == 9000 {
                assert_eq!(code, 0); // (R + 9000) / 10 = -99
            }
        }
        assert_eq!(observed_echo, echoes);
        assert_eq!(observed_no_echo, no_echo);
        assert_eq!(observed_no_coverage, 8_227_860);
        // Even excluding dry sentinels, at least 5% have measured reflectivity.
        let count = grib.grid().pixels();
        assert!((count - observed_no_coverage - observed_no_echo) * 20 >= count);
        if seconds == 40 {
            // 21 x 21 windows around Kansas City, Denver, Dallas, Chicago,
            // Atlanta and Oklahoma City are dry but inside the radar network.
            let mut dry_land = 0;
            for (y, x) in [
                (1589, 3542),
                (1525, 2501),
                (2221, 3320),
                (1311, 4237),
                (2124, 4560),
                (1952, 3248),
            ] {
                for row in y - 10..=y + 10 {
                    for col in x - 10..=x + 10 {
                        let code = field.pixels()[row * 7000 + col];
                        assert_ne!(code, 255);
                        dry_land += usize::from(code == 0);
                    }
                }
            }
            assert!(dry_land * 2 >= 6 * 21 * 21);
            // Gulf of Mexico (23 N, 90 W), Atlantic (28 N, 65 W),
            // and eastern Pacific (35 N, 129 W) are outside coverage.
            for (y, x) in [(3199, 3999), (2699, 6499), (1999, 99)] {
                assert_eq!(field.pixels()[y * 7000 + x], 255);
            }
            eprintln!("MRMS -99/-999 witness: {dry_land}/2646 covered land samples dry; 3 offshore samples uncovered");
        }
        eprintln!(
            "MRMS {stem}: {observed_echo} echo pixels, {} measured reflectivity samples",
            count - observed_no_coverage - observed_no_echo
        );
    }
    eprintln!("MRMS packed references checked: {checked}/{}", cases.len());
}

#[test]
#[ignore = "local CPU measurement using the NOAA CONUS fixture"]
fn measure_conus_frame_encoding() {
    let path =
        noaa_fixtures().join("MRMS_MergedReflectivityQCComposite_00.50_20261201-000040.grib2.gz");
    let field = quantize(&decode_gzip(&fs::read(path).unwrap()).unwrap()).unwrap();
    let bucket = field.meta.valid_unix / u32::from(BUCKET_S);
    let block_count = 7000usize.div_ceil(64) * 3500usize.div_ceil(64);

    let mut inputs = [field];
    for all_stored in [false, true] {
        let label = if all_stored {
            for code in &mut inputs[0].pixels {
                *code = (*code).clamp(74, 254);
            }
            "synthetic all-stored blocks"
        } else {
            "NOAA reflectivity"
        };
        let start = std::time::Instant::now();
        let frame = encode_frame(Domain::Conus, bucket, &inputs, None).unwrap();
        let elapsed = start.elapsed();
        let table = inflate(&frame.bytes[168..frame.head_len], le32(&frame.bytes[52..]));
        let stored = table[..32 * block_count]
            .chunks_exact(32)
            .filter(|entry| le32(&entry[4..]) > 0)
            .count();
        if all_stored {
            assert_eq!(stored, block_count);
        }
        eprintln!("{label}: {:.3} s wall per encode_frame, zstd level {}, {stored}/{block_count} blocks stored, {} bytes",
            elapsed.as_secs_f64(), crate::frame::ZLEVEL, frame.bytes.len());
    }
}
