//! Catch direct calls during cargo test as well. Clippy checks resolved methods,
//! including calls made through aliases and inferred receiver types.
use std::{fs, io, path::Path};

#[test]
fn stream_code_avoids_name_resolving_socket_apis() -> io::Result<()> {
    let mut directories = vec![Path::new(env!("CARGO_MANIFEST_DIR")).join("src/stream")];
    while let Some(dir) = directories.pop() {
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let path = entry.path();
            let kind = entry.file_type()?;
            if kind.is_dir() {
                directories.push(path);
            } else if kind.is_file() && path.extension().is_some_and(|ext| ext == "rs") {
                let source = fs::read_to_string(&path)?;
                let compact: String = source.split_whitespace().collect();
                for call in [
                    "TcpStream::connect(",
                    "to_socket_addrs(",
                    "TcpListener::bind(",
                    "UdpSocket::bind(",
                    "UdpSocket::connect(",
                    "UdpSocket::send_to(",
                    ".send_to(",
                ] {
                    assert!(!compact.contains(call), "{} uses {call}", path.display());
                }
            }
        }
    }
    Ok(())
}
