mod support;

use ed25519_dalek::{Signature, Signer, SigningKey, Verifier, VerifyingKey};
use sha2::{Digest, Sha256};
use wxsky_frames::{
    open_envelope, CldPixel, EnvelopeKind, Error, Frame, Grid, Head, Header, ModPixel, Pixel,
    StrictEd25519, Vector, MAX_FILE_BYTES, MISSING,
};

fn u32_at(bytes: &[u8], offset: usize) -> usize {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap()) as usize
}

fn set_u32(bytes: &mut [u8], offset: usize, value: usize) {
    bytes[offset..offset + 4].copy_from_slice(&(value as u32).to_le_bytes());
}

fn table_start(blob: &[u8]) -> usize {
    128 + usize::from(blob[48]) * 40
}

fn head_end(blob: &[u8]) -> usize {
    table_start(blob) + u32_at(blob, 56)
}

fn head_hash(blob: &[u8]) -> [u8; 32] {
    Sha256::digest(&blob[..head_end(blob)]).into()
}

fn round_trip<P: Pixel + core::fmt::Debug>(frame: Frame<P>, golden: &[u8]) {
    let encoded = frame.encode().unwrap();
    assert_eq!(encoded.bytes, golden);
    assert_eq!(encoded.head_len, head_end(golden));
    assert_eq!(encoded.head_sha256, head_hash(golden));
    let decoded = Frame::<P>::decode(golden, &encoded.head_sha256).unwrap();
    assert_eq!(decoded, frame);
    assert_eq!(decoded.encode().unwrap().bytes, golden);

    let head = Head::<P>::open(&golden[..encoded.head_len], &encoded.head_sha256).unwrap();
    assert_eq!(head.header(), frame.header);
    assert_eq!(head.inputs(), frame.inputs);
    assert_eq!(head.vectors(), frame.vectors);
    assert_eq!(head.file_len(), golden.len());
    assert_eq!(
        head.entries()
            .iter()
            .filter(|entry| entry.stored_len == 0)
            .count(),
        3
    );
    for index in 0..frame.tiles.len() {
        let range = head.stored_range(index).unwrap();
        assert_eq!(
            head.decode_tile(index, &golden[range]).unwrap(),
            frame.tiles[index]
        );
    }
    assert_eq!(head.stored_range(frame.tiles.len()), Err(Error::TileIndex));
    assert_eq!(head.decode_tile(1, &[0]), Err(Error::TrailingBytes));
}

#[test]
fn model_golden_round_trip_and_ranges() {
    round_trip(support::model(), support::MOD);
}

#[test]
fn satellite_golden_round_trip_and_ranges() {
    round_trip(support::satellite(), support::CLD);
}

#[test]
fn production_grid_shapes_and_domain_bounds() {
    let mut header = Header {
        domain: 1,
        bucket: 500_000,
        run_init_unix: 1_799_978_400,
        grid: Grid {
            lat0: 90_000_000,
            lon0: -180_000_000,
            dlat: 250_000,
            dlon: 250_000,
            nx: 1440,
            ny: 721,
        },
    };
    assert_eq!(header.auxiliary_dimensions::<ModPixel>(), Ok((360, 180)));
    header.grid.lon0 += 250_000;
    assert_eq!(header.auxiliary_dimensions::<ModPixel>(), Ok((360, 180)));
    header.run_init_unix = 0;
    header.grid = Grid {
        lat0: 71_975_000,
        lon0: -179_975_000,
        dlat: 50_000,
        dlon: 50_000,
        nx: 600,
        ny: 240,
    };
    assert_eq!(header.auxiliary_dimensions::<CldPixel>(), Ok((10, 4)));
    header.grid.nx += 1;
    assert_eq!(header.auxiliary_dimensions::<CldPixel>(), Err(Error::Grid));
    header.grid.nx -= 1;
    header.grid.ny += 1;
    assert_eq!(header.auxiliary_dimensions::<CldPixel>(), Err(Error::Grid));
    header.grid.ny -= 1;
    header.grid.lat0 += 50_000;
    assert_eq!(header.auxiliary_dimensions::<CldPixel>(), Err(Error::Grid));
    header.run_init_unix = 1_799_978_400;
    header.grid = Grid {
        lat0: 49_995_000,
        lon0: -130_005_000,
        dlat: 30_000,
        dlon: 30_000,
        nx: 1799,
        ny: 1059,
    };
    assert!(header.auxiliary_dimensions::<ModPixel>().is_ok());
    header.grid = Grid {
        lat0: 0,
        lon0: 0,
        dlat: 1000,
        dlon: 1000,
        nx: 8192,
        ny: 8192,
    };
    assert_eq!(header.auxiliary_dimensions::<ModPixel>(), Err(Error::Size));
}

#[test]
fn model_and_satellite_headers_refuse_wrong_magic_version_lengths_and_caps() {
    assert_eq!(
        Frame::<CldPixel>::decode(support::MOD, &head_hash(support::MOD)),
        Err(Error::Magic)
    );
    let mut blob = support::CLD.to_vec();
    for (offset, replacement, error) in [
        (4, 2, Error::Version),
        (5, 2, Error::Version),
        (6, 127, Error::Header),
        (8, 0, Error::Header),
        (9, 6, Error::Header),
        (10, 1, Error::Header),
        (11, 32, Error::Header),
        (12, 128, Error::Header),
        (13, 18, Error::Header),
        (14, 0, Error::Header),
        (40, 2, Error::Header),
        (44, 2, Error::Header),
        (49, 1, Error::Header),
        (52, 0, Error::Header),
        (64, 1, Error::Header),
        (127, 1, Error::Header),
        (129, 1, Error::Inputs),
    ] {
        let original = blob[offset];
        blob[offset] = replacement;
        assert_eq!(
            Frame::<CldPixel>::decode(&blob, &head_hash(&blob)),
            Err(error),
            "byte {offset}"
        );
        blob[offset] = original;
    }
    set_u32(&mut blob, 60, MAX_FILE_BYTES);
    assert_eq!(
        Frame::<CldPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Size)
    );
    set_u32(&mut blob, 56, u32::MAX as usize);
    assert_eq!(Frame::<CldPixel>::decode(&blob, &[0; 32]), Err(Error::Size));
    assert!(matches!(
        Head::<CldPixel>::open(&vec![0; (1 << 20) + 1], &[0; 32]),
        Err(Error::Size)
    ));
    assert_eq!(
        Frame::<CldPixel>::decode(&vec![0; MAX_FILE_BYTES + 1], &[0; 32]),
        Err(Error::Size)
    );
}

#[test]
fn model_run_init_is_validated_on_both_encode_and_decode() {
    let mut frame = support::model();
    let mut blob = support::MOD.to_vec();
    for invalid in [0, 1_800_000_001, u32::MAX] {
        frame.header.run_init_unix = invalid;
        assert!(matches!(frame.encode(), Err(Error::Header)));
        set_u32(&mut blob, 64, invalid as usize);
        assert_eq!(
            Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
            Err(Error::Header)
        );
    }
    // Frame validity accepts even the earliest run for this valid hour.
    // The index policy applies any stricter freshness or lead-time limit.
    for run_init_unix in [1, 1_800_000_000] {
        frame.header.run_init_unix = run_init_unix;
        let encoded = frame.encode().unwrap();
        assert_eq!(u32_at(&encoded.bytes, 64), run_init_unix as usize);
        assert_eq!(
            Frame::decode(&encoded.bytes, &encoded.head_sha256),
            Ok(frame.clone())
        );
    }

    blob = support::MOD.to_vec();
    blob[68] = 1;
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Header)
    );
    let mut frame = support::satellite();
    frame.header.run_init_unix = 1;
    assert!(matches!(frame.encode(), Err(Error::Header)));
}

#[test]
fn authenticated_model_brackets_require_the_same_run() {
    let open =
        |blob: &[u8]| Head::<ModPixel>::open(&blob[..head_end(blob)], &head_hash(blob)).unwrap();
    let earlier = open(support::MOD);
    let mut blob = support::MOD.to_vec();
    set_u32(&mut blob, 16, 500_001);
    let later = open(&blob);
    assert_eq!(earlier.require_bracketing_run(&later), Ok(()));
    assert_eq!(later.require_bracketing_run(&earlier), Err(Error::Header));
    assert_eq!(earlier.require_bracketing_run(&earlier), Err(Error::Header));

    for (offset, changed) in [(16, 500_002), (64, 1_800_000_000), (24, 179_750_002)] {
        let original = u32_at(&blob, offset);
        set_u32(&mut blob, offset, changed);
        assert_eq!(
            earlier.require_bracketing_run(&open(&blob)),
            Err(Error::Header)
        );
        set_u32(&mut blob, offset, original);
    }
    blob[8] -= 1;
    assert_eq!(
        earlier.require_bracketing_run(&open(&blob)),
        Err(Error::Header)
    );
}

#[test]
fn source_records_and_encoder_shapes_are_strict() {
    let mut blob = support::MOD.to_vec();
    blob[168..208].copy_from_slice(&support::MOD[128..168]);
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Inputs)
    );
    let mut frame = support::model();
    frame.inputs.swap(0, 1);
    assert!(matches!(frame.encode(), Err(Error::Inputs)));
    frame.inputs.swap(0, 1);
    frame.tiles[2].pixels[2] = frame.tiles[2].pixels[0];
    assert!(matches!(frame.encode(), Err(Error::Pixel)));
    frame.tiles[2].pixels[2] = ModPixel::NO_COVERAGE;
    frame.tiles[3].pixels.pop();
    assert!(matches!(frame.encode(), Err(Error::Length)));
    let mut frame = support::satellite();
    frame.vectors[0] = Vector { x: -128, y: 4 };
    assert!(matches!(frame.encode(), Err(Error::Vector)));
}

fn model_table() -> Vec<u8> {
    zstd::bulk::decompress(
        &support::MOD[table_start(support::MOD)..head_end(support::MOD)],
        u32_at(support::MOD, 52),
    )
    .unwrap()
}

fn model_with_table_and_data(table: &[u8], data: &[u8]) -> Vec<u8> {
    let stored_table = zstd::bulk::compress(table, 19).unwrap();
    let mut blob = support::MOD[..table_start(support::MOD)].to_vec();
    set_u32(&mut blob, 56, stored_table.len());
    set_u32(&mut blob, 60, data.len());
    blob.extend_from_slice(&stored_table);
    blob.extend_from_slice(data);
    blob
}

#[test]
fn descriptors_refuse_nonmonotonic_offsets_and_invalid_empty_tiles() {
    let mut table = model_table();
    let data = &support::MOD[head_end(support::MOD)..];
    // The third entry is the second stored tile.
    let second_offset = u32_at(&table, 64);
    for incorrect_offset in [0, second_offset - 1, second_offset + 1, u32::MAX as usize] {
        set_u32(&mut table, 64, incorrect_offset);
        let blob = model_with_table_and_data(&table, data);
        assert_eq!(
            Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
            Err(Error::TileOrder)
        );
    }
    set_u32(&mut table, 64, second_offset);
    table[32 + 16] = 1;
    let blob = model_with_table_and_data(&table, data);
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Table)
    );
    table[32 + 16] = 0;
    set_u32(&mut table, 4, 25_000);
    let blob = model_with_table_and_data(&table, data);
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Table)
    );
}

fn model_with_block(stored: &[u8]) -> Vec<u8> {
    let mut table = model_table();
    let data = &support::MOD[head_end(support::MOD)..];
    let first_len = u32_at(&table, 4);
    set_u32(&mut table, 4, stored.len());
    table[16..32].copy_from_slice(&Sha256::digest(stored)[..16]);
    for entry in [2, 4] {
        let offset = u32_at(&table, entry * 32) - first_len + stored.len();
        set_u32(&mut table, entry * 32, offset);
    }
    let mut updated = stored.to_vec();
    updated.extend_from_slice(&data[first_len..]);
    model_with_table_and_data(&table, &updated)
}

#[test]
fn authenticated_compression_refuses_wrong_sizes_and_extra_members() {
    let start = head_end(support::MOD);
    let stored = &support::MOD[start..start + u32_at(&model_table(), 4)];
    let mut extra = stored.to_vec();
    extra.extend_from_slice(stored);
    let blob = model_with_block(&extra);
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::TrailingBytes)
    );
    let wrong = zstd::bulk::compress(&[0; 24_577], 19).unwrap();
    let blob = model_with_block(&wrong);
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Length)
    );
    let mut checksum_flag = stored.to_vec();
    checksum_flag[4] |= 4;
    let blob = model_with_block(&checksum_flag);
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Compression)
    );

    let table = model_table();
    let blob = model_with_table_and_data(&table[..table.len() - 1], &support::MOD[start..]);
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Length)
    );
}

#[test]
fn authenticated_pixels_are_checked_after_inflate() {
    let start = head_end(support::MOD);
    let first_len = u32_at(&model_table(), 4);
    let mut raw = zstd::bulk::decompress(&support::MOD[start..start + first_len], 24_576).unwrap();
    for (index, bad) in [(0, 251), (4096 * 3, 0), (4096 * 4, 254), (4096 * 5, 0x80)] {
        let original = raw[index];
        raw[index] = bad;
        let blob = model_with_block(&zstd::bulk::compress(&raw, 19).unwrap());
        assert_eq!(
            Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
            Err(Error::Pixel)
        );
        raw[index] = original;
    }
    let mut raw = vec![255; 24_576];
    raw[4096 * 5..].fill(0);
    let blob = model_with_block(&zstd::bulk::compress(&raw, 19).unwrap());
    assert_eq!(
        Frame::<ModPixel>::decode(&blob, &head_hash(&blob)),
        Err(Error::Table)
    );
}

#[test]
fn clear_model_pixel_requires_missing_top() {
    let mut frame = support::model();
    frame.tiles[0].pixels[0].tot = 0;
    assert!(matches!(frame.encode(), Err(Error::Pixel)));
    frame.tiles[0].pixels[0].top = MISSING;
    let encoded = frame.encode().unwrap();
    assert_eq!(
        Frame::decode(&encoded.bytes, &encoded.head_sha256),
        Ok(frame)
    );
}

fn mutated_frames<P: Pixel>(golden: &[u8], mut state: u32) {
    let hash = head_hash(golden);
    for end in 0..golden.len() {
        assert!(
            Frame::<P>::decode(&golden[..end], &hash).is_err(),
            "truncation at {end}"
        );
    }
    let mut blob = golden.to_vec();
    // One bit per byte, selected by a fixed xorshift seed. Preserve the trusted
    // hash so this also witnesses the authenticated rejection of payload flips.
    for index in 0..blob.len() {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        let mask = 1 << (state & 7);
        blob[index] ^= mask;
        assert!(
            Frame::<P>::decode(&blob, &hash).is_err(),
            "bit flip at {index}"
        );
        blob[index] ^= mask;
    }
    blob.push(0);
    assert!(matches!(
        Frame::<P>::decode(&blob, &hash),
        Err(Error::TrailingBytes)
    ));
}

#[test]
fn fixed_seed_bit_flips_and_every_truncation() {
    mutated_frames::<ModPixel>(support::MOD, 0x97b9_1441);
    mutated_frames::<CldPixel>(support::CLD, 0x1d50_976a);
}

fn envelope(magic: [u8; 4], raw: &[u8], sign: impl FnOnce(&[u8]) -> Signature) -> Vec<u8> {
    let mut message = magic.to_vec();
    message.push(1);
    let mut bytes = message.clone();
    message.extend_from_slice(raw);
    bytes.extend_from_slice(&[0; 3]);
    bytes.extend_from_slice(&sign(&message).to_bytes());
    bytes.extend_from_slice(&(raw.len() as u32).to_le_bytes());
    bytes.extend_from_slice(&zstd::bulk::compress(raw, 19).unwrap());
    bytes
}

#[test]
fn cloud_signatures_cover_envelope_kind_and_reject_radar_magics() {
    let key = SigningKey::from_bytes(&[0x37; 32]);
    let wrong = SigningKey::from_bytes(&[0x21; 32]);
    let trust = [wrong.verifying_key(), key.verifying_key()];
    let verifier = StrictEd25519(&trust);
    let raw = br#"{"fmt":1}"#;
    for (magic, radar_magic, kind) in [
        (*b"BNCI", *b"BNRI", EnvelopeKind::Index),
        (*b"BNCS", *b"BNRS", EnvelopeKind::Sources),
    ] {
        let mut bytes = envelope(magic, raw, |message| key.sign(message));
        assert_eq!(open_envelope(kind, &bytes, &verifier).unwrap(), raw);
        assert_eq!(
            open_envelope(kind, &bytes, &StrictEd25519(&trust[..1])),
            Err(Error::Signature)
        );
        assert_eq!(
            open_envelope(kind, &bytes, &StrictEd25519(&[])),
            Err(Error::Signature)
        );
        bytes[10] ^= 1;
        assert_eq!(
            open_envelope(kind, &bytes, &verifier),
            Err(Error::Signature)
        );

        let mut radar = envelope(radar_magic, raw, |message| key.sign(message));
        assert_eq!(open_envelope(kind, &radar, &verifier), Err(Error::Magic));
        radar[..4].copy_from_slice(&magic);
        assert_eq!(
            open_envelope(kind, &radar, &verifier),
            Err(Error::Signature)
        );
    }
    let mut bytes = envelope(*b"BNCI", raw, |message| key.sign(message));
    assert_eq!(
        open_envelope(EnvelopeKind::Sources, &bytes, &verifier),
        Err(Error::Magic)
    );
    bytes[3] = b'S';
    assert_eq!(
        open_envelope(EnvelopeKind::Sources, &bytes, &verifier),
        Err(Error::Signature)
    );
}

#[test]
fn cloud_envelope_requires_strict_ed25519_for_small_order_key() {
    // A = identity, R = basepoint, S = 1. The ordinary verification equation
    // holds since [H(R,A,M)]A is identity. R itself has prime order.
    let mut identity = [0; 32];
    identity[0] = 1;
    let weak = VerifyingKey::from_bytes(&identity).unwrap();
    let mut forged = [0; 64];
    forged[..32].fill(0x66);
    forged[0] = 0x58;
    forged[32] = 1;
    let signature = Signature::from_bytes(&forged);
    let bytes = envelope(*b"BNCI", br#"{"fmt":1}"#, |message| {
        assert!(weak.verify(message, &signature).is_ok());
        assert!(weak.verify_strict(message, &signature).is_err());
        signature
    });
    assert_eq!(
        open_envelope(EnvelopeKind::Index, &bytes, &StrictEd25519(&[weak])),
        Err(Error::Signature)
    );
}

#[test]
fn envelope_refuses_versions_lengths_and_trailing_data() {
    let key = SigningKey::from_bytes(&[0x37; 32]);
    let trust = [key.verifying_key()];
    let verifier = StrictEd25519(&trust);
    let mut bytes = envelope(*b"BNCI", br#"{"fmt":1}"#, |message| key.sign(message));
    bytes[4] = 2;
    assert_eq!(
        open_envelope(EnvelopeKind::Index, &bytes, &verifier),
        Err(Error::Version)
    );
    bytes[4] = 1;
    bytes[7] = 1;
    assert_eq!(
        open_envelope(EnvelopeKind::Index, &bytes, &verifier),
        Err(Error::Header)
    );
    bytes[7] = 0;
    bytes.push(0);
    assert_eq!(
        open_envelope(EnvelopeKind::Index, &bytes, &verifier),
        Err(Error::TrailingBytes)
    );
    bytes.pop();
    set_u32(&mut bytes, 72, 65_537);
    assert_eq!(
        open_envelope(EnvelopeKind::Index, &bytes, &verifier),
        Err(Error::Size)
    );
    assert_eq!(
        open_envelope(EnvelopeKind::Index, &vec![0; 65_613], &verifier),
        Err(Error::Size)
    );
}
