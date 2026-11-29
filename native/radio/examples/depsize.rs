//! Links what the stream feature will use (one rustls client config with the ring provider and the Mozilla roots, a
//! ClientHello written into memory, the symphonia registries), so its size shows what the stream dependencies cost a
//! binary once S3 / S4 call them. No network, no files. `cargo run --release --features stream --example depsize`.
use std::sync::Arc;

fn main() {
    let roots = rustls::RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let cfg = rustls::ClientConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .unwrap()
        .with_root_certificates(roots)
        .with_no_client_auth();
    let name = rustls::pki_types::ServerName::try_from("example.com").unwrap();
    let mut conn = rustls::ClientConnection::new(Arc::new(cfg), name).unwrap();
    let mut hello = Vec::new();
    conn.write_tls(&mut hello).unwrap();
    // every enabled format reader and decoder is reachable from these two registries
    let probe = symphonia::default::get_probe();
    let codecs = symphonia::default::get_codecs();
    let sha = ring::digest::digest(&ring::digest::SHA256, &hello);
    println!("ClientHello {} bytes (sha256 {:02x}{:02x}..), probe {:p}, codecs {:p}", hello.len(),
             sha.as_ref()[0], sha.as_ref()[1], probe, codecs);
}
