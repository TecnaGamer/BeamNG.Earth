//! Terrain heights of the instruction files.
//!
//! A tile is a square of 2^k cells, so 2^k + 1 posts a side: neighbours both
//! hold their shared edge. A child covers a quarter of its parent at half the
//! spacing. It takes the parent's posts and stores only corrections to a
//! prediction of the posts between them. Heights are whole millimetres.
//! The format is described in `research/places/terrain2/FORMAT.md`.
#![forbid(unsafe_code)]

mod code;
mod coder;
pub mod set;

pub use code::{decode, encode, Edge, Head, MAX_HEIGHT, MAX_K};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    /// Shorter than its header.
    Short,
    /// A header value outside its range, or bits nobody defined.
    Header,
    /// The parent's posts are missing, not wanted, or of the wrong number.
    Base,
    /// The number of heights does not fit the header.
    Size,
    /// A height outside +-2^24 mm.
    Range,
    /// Bytes are left over, or the last one is a zero.
    Tail,
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        write!(f, "terrain: {self:?}")
    }
}
impl std::error::Error for Error {}
pub type Result<T> = std::result::Result<T, Error>;

/// The posts of a parent (2^k cells a side) that the child in column `x`, row
/// `y` starts from. Children are half as wide: x and y are 0 or 1.
pub fn quarter(parent: &[i32], k: u8, x: usize, y: usize) -> Result<Vec<i32>> {
    if k == 0 || k > MAX_K || x > 1 || y > 1 {
        return Err(Error::Header);
    }
    let (n, half) = (1usize << k, 1usize << (k - 1));
    if parent.len() != (n + 1) * (n + 1) {
        return Err(Error::Size);
    }
    let rows = (0..=half).map(|r| (y * half + r) * (n + 1) + x * half);
    Ok(rows
        .flat_map(|a| parent[a..=a + half].iter().copied())
        .collect())
}
