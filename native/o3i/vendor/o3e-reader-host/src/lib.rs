//! Checked access to a format-2 site for the programs here and for other hosts.
#![forbid(unsafe_code)]
pub mod buildings;
mod canonical;
pub mod frame;
pub mod site;
pub mod store;

use brotli_decompressor::{BrotliDecompressStream, BrotliResult, BrotliState, StandardAlloc};
use o3e_reader::{digest::sha256, error::Code};
use std::{
    fs::{self, File},
    io::{self, Read},
    path::Path,
};
use Error::*;

#[derive(Clone, Debug, PartialEq)]
pub enum Error {
    Usage,
    Integrity(&'static str),
    Unsupported(&'static str),
    Core(Code),
    Io(io::ErrorKind),
}

pub type Result<T> = std::result::Result<T, Error>;

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Io(e.kind())
    }
}
impl From<o3e_reader::error::Error> for Error {
    fn from(e: o3e_reader::error::Error) -> Self {
        Core(e.code)
    }
}

impl Error {
    /// Exit status, class and detail. The detail never names a path.
    pub fn describe(&self) -> (u8, &'static str, String) {
        match *self {
            Usage => (2, "USAGE", "arguments".to_owned()),
            Io(kind) => (3, "TRANSIENT", format!("{kind:?}")),
            Integrity(reason) => (4, "INTEGRITY", reason.to_owned()),
            Unsupported(reason) => (5, "UNSUPPORTED", reason.to_owned()),
            Core(code) => {
                let (status, class) = match code {
                    Code::Version | Code::RulesVersion | Code::Critical | Code::FrameError => {
                        (5, "UNSUPPORTED")
                    }
                    Code::Allocation => (3, "TRANSIENT"),
                    _ => (4, "INTEGRITY"),
                };
                (status, class, format!("{code:?} {}", code as u16))
            }
        }
    }

    /// The pinned bytes could not be obtained, so a later call may succeed.
    /// Every other error repeats for the same pin.
    pub fn transient(&self) -> bool {
        matches!(
            self,
            Io(_) | Core(Code::Allocation) | Integrity("stored" | "symlink" | "file-type" | "size")
        )
    }
}

pub fn area_name(s: &str) -> bool {
    !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

// Only constants, the validated area and verified lowercase digests enter paths.
pub(crate) fn read(site: &Path, relative: &str, cap: usize) -> Result<Vec<u8>> {
    let mut path = site.to_path_buf();
    for part in relative.split('/') {
        path.push(part);
        if fs::symlink_metadata(&path)?.is_symlink() {
            return Err(Integrity("symlink"));
        }
    }
    if !path.is_file() {
        return Err(Integrity("file-type"));
    }
    let mut bytes = Vec::new();
    File::open(path)?
        .take(cap as u64 + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() > cap {
        return Err(Integrity("size"));
    }
    Ok(bytes)
}

pub fn hex(bytes: &[u8; 32]) -> String {
    use std::fmt::Write;
    let mut s = String::with_capacity(64);
    for b in bytes {
        write!(s, "{b:02x}").expect("string write");
    }
    s
}

/// One stored object, checked against its digest and inflated to exactly
/// `raw` bytes. The caller checks the root.
pub(crate) fn stored(site: &Path, sha: &str, bytes: usize, raw: usize) -> Result<Vec<u8>> {
    let path = format!("objects/{}/{sha}.o3i.br", &sha[..2]);
    let data = read(site, &path, o3e_reader::container::MAX_OBJECT)?;
    if hex(&sha256(&data)) != sha {
        return Err(Integrity("stored"));
    }
    // The right bytes with another length in the index: no later try helps.
    if data.len() != bytes {
        return Err(Integrity("stored-size"));
    }
    decompress(&data, raw)
}

fn decompress(stored: &[u8], raw: usize) -> Result<Vec<u8>> {
    let mut state = BrotliState::new_strict(
        StandardAlloc::default(),
        StandardAlloc::default(),
        StandardAlloc::default(),
    );
    let mut data = vec![0; raw];
    let mut remaining = stored.len();
    let mut available = data.len();
    let mut written = 0;
    let status = BrotliDecompressStream(
        &mut remaining,
        &mut 0,
        stored,
        &mut available,
        &mut written,
        &mut data,
        &mut 0,
        &mut state,
    );
    if !matches!(status, BrotliResult::ResultSuccess) || remaining != 0 || written != raw {
        return Err(Integrity("brotli"));
    }
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exactly_one_complete_brotli_stream_of_the_declared_size() {
        let stream = b"\x0b\x01\x80abc\x03";
        assert_eq!(decompress(stream, 3).unwrap(), b"abc");
        for end in 0..stream.len() {
            assert!(decompress(&stream[..end], 3).is_err());
        }
        assert!(decompress(&stream.repeat(2), 3).is_err());
        assert!(decompress(stream, 2).is_err());
        assert!(decompress(stream, 4).is_err());
    }
}
