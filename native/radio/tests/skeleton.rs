//! S0: the crate builds with each feature set, and the stream feature's dependencies work on this target (the zig /
//! mingw ring build was R1_PLAN's named risk). No network, no files: the TLS client writes its first flight into memory.

#[test]
fn the_skeleton_builds() {
    // (every module is empty in S0; this only proves the crate and its features compile and link)
}

#[cfg(feature = "stream")]
#[test]
fn rustls_with_ring_and_the_mozilla_roots_writes_a_client_hello() {
    use std::sync::Arc;
    let roots = rustls::RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
    assert!(roots.len() > 100, "webpki-roots holds {} roots", roots.len());
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let cfg = rustls::ClientConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .expect("TLS 1.2 / 1.3 with ring")
        .with_root_certificates(roots)
        .with_no_client_auth();
    let name = rustls::pki_types::ServerName::try_from("example.com").unwrap();
    // ring's RNG and X25519 key generation run here (the ClientHello's random and key share)
    let mut conn = rustls::ClientConnection::new(Arc::new(cfg), name).expect("client connection");
    let mut out = Vec::new();
    conn.write_tls(&mut out).expect("ClientHello");
    assert!(out.len() > 100, "ClientHello is {} bytes", out.len());
    assert_eq!(out[0], 0x16, "a TLS handshake record");
}

#[cfg(feature = "stream")]
#[test]
fn symphonia_has_exactly_the_codecs_r1_needs() {
    use symphonia::core::codecs::audio::well_known::*;
    let reg = symphonia::default::get_codecs();
    for (name, id) in [("MP3", CODEC_ID_MP3), ("AAC", CODEC_ID_AAC), ("Vorbis", CODEC_ID_VORBIS), ("FLAC", CODEC_ID_FLAC)] {
        assert!(reg.get_audio_decoder(id).is_some(), "{name} decoder missing");
    }
    // not built in R1 (no default features): PCM, ADPCM, ALAC
    for (name, id) in [("PCM s16le", CODEC_ID_PCM_S16LE), ("ALAC", CODEC_ID_ALAC)] {
        assert!(reg.get_audio_decoder(id).is_none(), "{name} decoder should not be built");
    }
}

#[cfg(feature = "stream")]
#[test]
fn ring_digest_known_answer() {
    // sha256("abc"), FIPS 180-2 B.1: ring's own assembly (or its C fallback) on this target
    let d = ring::digest::digest(&ring::digest::SHA256, b"abc");
    let hex: String = d.as_ref().iter().map(|b| format!("{b:02x}")).collect();
    assert_eq!(hex, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
}
