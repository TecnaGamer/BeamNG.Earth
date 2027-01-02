//! The ground cover, ESA WorldCover: one large picture for 3 x 3 degrees, read
//! in blocks of 256 KB and kept in the cache as the Python server keeps them
//! (rangeread.RemoteFile). Which blocks a place needs only the reader knows.
//! Here a block is named like a cell: the number of its file and its own.
use super::part::{content_range, unwritten, Cell, Copy, Fault, Way};
use crate::elevation::fetch::{client::Rules, store};
use std::{
    cell::Cell as Shared,
    path::{Path, PathBuf},
};

/// The release that maprasters.py reads, as its folder in the cache.
pub const RELEASE: &str = "v200-2021";
/// Where its files are.
pub const URL: &str = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map";
/// Files from west to east and from north to south, 3 degrees each.
const ACROSS: u16 = 120;
const DOWN: u16 = 60;
/// rangeread.BLOCK.
const BLOCK: u64 = 256 << 10;
/// The most blocks of one request (rangeread.PAR_BLOCKS).
const RUN: usize = 8;
/// Larger than any of them, and few enough blocks for a cell's numbers.
const LIMIT: u64 = 1 << 30;

/// The host (netfetch's policy), but given up as early as the tile host.
pub(super) const COVER: Rules = Rules {
    rate: 20.,
    burst: 40.,
    spare: 0.,
    attempts: 2,
    delay: 0.25,
    open: 30.,
};

pub(super) struct Blocks {
    pub url: String,
    /// `mapdata/raw/worldcover/RELEASE` in the cache.
    pub folder: PathBuf,
}

/// `N45E006`: its south-west corner. Numbered from the north-west.
fn name(file: u16) -> String {
    let (row, column) = (file / ACROSS, file % ACROSS);
    let north = 90 - 3 * (i32::from(row) + 1);
    let east = 3 * i32::from(column) - 180;
    let (n, e) = (
        if north < 0 { 'S' } else { 'N' },
        if east < 0 { 'W' } else { 'E' },
    );
    format!("{n}{:02}{e}{:03}", north.abs(), east.abs())
}

/// Another process may hold the block there.
fn stored(path: &Path) -> bool {
    path.metadata().is_ok_and(|m| m.is_file() && m.len() > 0)
}

impl Blocks {
    pub(super) fn covers((file, _): Cell) -> bool {
        file < ACROSS * DOWN
    }

    fn dir(&self, file: u16) -> PathBuf {
        self.folder.join(name(file))
    }

    pub(super) fn file(&self, (file, block): Cell) -> PathBuf {
        self.dir(file).join(format!("{block}.blk"))
    }

    /// The host has said that there is no such file: open sea.
    fn nothing(&self, file: u16) -> PathBuf {
        self.dir(file).join("404")
    }

    /// The length of the whole file, once an answer has named it.
    fn size(&self, file: u16) -> Option<u64> {
        let text = store::read(&self.dir(file).join("size"), 32).ok()?;
        let size = std::str::from_utf8(&text).ok()?.trim().parse().ok()?;
        (1..=LIMIT).contains(&size).then_some(size)
    }

    /// A block has its full length. One of only zeros can be from a power cut.
    pub(super) fn copy(&self, cell: Cell) -> Copy {
        if self.nothing(cell.0).is_file() {
            return Copy::Whole;
        }
        let Some(size) = self.size(cell.0) else {
            return Copy::None;
        };
        let length = BLOCK.min(size.saturating_sub(u64::from(cell.1) * BLOCK));
        if length == 0 {
            return Copy::Whole; // past the end: there is no such block
        }
        match store::read(&self.file(cell), BLOCK as usize) {
            Ok(data) if data.len() as u64 != length => Copy::None,
            Ok(data) if data.iter().all(|&b| b == 0) => Copy::Empty,
            Ok(_) => Copy::Whole,
            Err(_) => Copy::None,
        }
    }

    /// Brings these blocks of one file into the cache.
    pub(super) fn fetch(
        &self,
        way: &Way,
        blocks: &[Cell],
        done: &mut dyn FnMut(Cell),
    ) -> Result<(), Fault> {
        let mut blocks = blocks.to_vec();
        blocks.sort_unstable();
        for run in blocks.chunk_by(|a, b| a.0 == b.0 && a.1 + 1 == b.1) {
            for some in run.chunks(RUN) {
                self.run(way, some)?;
                some.iter().for_each(|&block| done(block));
            }
        }
        Ok(())
    }

    fn run(&self, way: &Way, blocks: &[Cell]) -> Result<(), Fault> {
        let (file, first) = blocks[0];
        let known = self.size(file);
        let start = u64::from(first) * BLOCK;
        let end = (start + blocks.len() as u64 * BLOCK).min(known.unwrap_or(LIMIT));
        if start >= end || self.nothing(file).is_file() {
            return Ok(());
        }
        let status = Shared::new(0);
        let url = format!(
            "{}/ESA_WorldCover_10m_2021_v200_{}_Map.tif",
            self.url,
            name(file)
        );
        let part = way.client.send((end - start) as usize, &way.stop, || {
            status.set(0);
            let part = way.transport.range(&url, start..end, "")?;
            status.set(part.answer.status);
            Ok(part)
        });
        let part = match part {
            Err(_) if status.get() == 404 => {
                return store::put(&self.nothing(file), &[], |path| path.is_file())
                    .map_err(unwritten);
            }
            other => other.map_err(Fault::Host)?,
        };
        let (status, body) = (part.answer.status, part.answer.body);
        if status != 206 {
            return Err(Fault::Host(format!("HTTP {status} for a part of a file")));
        }
        let Some([from, last, total]) = part.content_range.as_deref().and_then(content_range)
        else {
            return Err(Fault::Host("no Content-Range".into()));
        };
        if total > LIMIT || known.is_some_and(|size| size != total) {
            return Err(Fault::Lasting("another file than before".into()));
        }
        let end = end.min(total);
        if (from, last.checked_add(1)) != (start, Some(end)) || body.len() as u64 != end - start {
            let (got, asked) = (body.len(), end.saturating_sub(start));
            return Err(Fault::Host(format!("{got} bytes instead of {asked}")));
        }
        if known.is_none() {
            let path = self.dir(file).join("size");
            store::put_safely(&path, total.to_string().as_bytes(), stored).map_err(unwritten)?;
        }
        for (&block, data) in blocks.iter().zip(body.chunks(BLOCK as usize)) {
            store::put_safely(&self.file(block), data, stored).map_err(unwritten)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_files_are_named_and_cut_as_pythons() {
        let names = [0, 119, 120, 1742, 3480, 3600, 7199].map(name);
        let want = [
            "N87W180", "N87E177", "N84W180", "N45E006", "N00W180", "S03W180", "S90E177",
        ];
        assert_eq!(names, want);
        let rasters = include_str!("../../../../../server/maprasters.py");
        let reads = include_str!("../../../../../server/rangeread.py");
        let has = |text: &str, start: &str| text.lines().any(|line| line.starts_with(start));
        assert!(has(rasters, &format!("WORLDCOVER_RELEASE = \"{RELEASE}\"")));
        assert!(rasters.contains(URL));
        assert!(has(rasters, "WORLDCOVER_FILE_DEG = 3"));
        assert!(has(reads, "BLOCK = 256 * 1024"));
        let runs = reads.lines().find(|line| line.starts_with("PAR_BLOCKS = "));
        assert!(runs.unwrap().ends_with(&format!(" {RUN})")));
    }
}
