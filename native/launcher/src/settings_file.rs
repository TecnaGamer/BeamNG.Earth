//! One bounded read for launcher preferences and per-generation mod settings.
use std::{
    fs::File,
    io::{self, Read},
    path::Path,
};

pub const MAX_BYTES: u64 = 1 << 20;

/// Missing and not-a-directory errors let the mod reader try its alternate
/// spelling. Once a file is open, a failed read must not select a newer one.
pub fn read(path: &Path) -> io::Result<Vec<u8>> {
    let metadata = path.metadata()?;
    if !metadata.is_file() {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    if metadata.len() > MAX_BYTES {
        return Err(io::ErrorKind::FileTooLarge.into());
    }
    let mut data = Vec::with_capacity(metadata.len() as usize);
    File::open(path)?
        .take(MAX_BYTES + 1)
        .read_to_end(&mut data)
        .map_err(io::Error::other)?;
    if data.len() as u64 > MAX_BYTES {
        return Err(io::ErrorKind::FileTooLarge.into());
    }
    Ok(data)
}
