//! Half-open reads of a single PMTiles archive. Transport, retries and
//! mirror selection belong to the caller. A new release needs a new source.
use std::{
    fs::File,
    io::{Seek, SeekFrom},
    ops::Range,
    path::Path,
};

const HEADER: u64 = 127;
pub const MAX_READ: u64 = 64 << 20;

pub trait Source {
    /// Only the initial header read may stop early at the end of an archive.
    fn read(&mut self, range: Range<u64>, allow_short: bool) -> Result<Vec<u8>, String>;

    /// Check before serving cached bytes, too. Discard this source and
    /// all its directories and tiles when the archive identity changes.
    fn valid(&self) -> bool {
        true
    }
}

fn requested(range: &Range<u64>, allow_short: bool) -> Result<u64, String> {
    let len = range
        .end
        .checked_sub(range.start)
        .ok_or("reversed archive range")?;
    if !(1..=MAX_READ).contains(&len) {
        return Err("archive range outside read budget".into());
    }
    if allow_short && (range.start != 0 || len < HEADER) {
        return Err("short reads require an archive header prefix".into());
    }
    Ok(len)
}

fn local_range(range: Range<u64>, allow_short: bool, size: u64) -> Result<Range<u64>, String> {
    requested(&range, allow_short)?;
    if range.end <= size {
        Ok(range)
    } else if allow_short && size >= HEADER {
        Ok(0..size)
    } else {
        Err("archive read past end of file".into())
    }
}

impl Source for &[u8] {
    fn read(&mut self, range: Range<u64>, allow_short: bool) -> Result<Vec<u8>, String> {
        let r = local_range(range, allow_short, self.len() as u64)?;
        // Both endpoints lie within this slice, including on 32-bit hosts.
        Ok(self[r.start as usize..r.end as usize].to_vec())
    }
}

/// Open one immutable local archive once. Replacing the path does not
/// redirect later reads to a different file.
pub struct FileSource {
    file: File,
    size: u64,
}

impl FileSource {
    pub fn open(path: &Path) -> Result<Self, String> {
        let file = File::open(path).map_err(|e| e.to_string())?;
        let size = file.metadata().map_err(|e| e.to_string())?.len();
        Ok(Self { file, size })
    }
}

impl Source for FileSource {
    fn read(&mut self, range: Range<u64>, allow_short: bool) -> Result<Vec<u8>, String> {
        let r = local_range(range, allow_short, self.size)?;
        self.file
            .seek(SeekFrom::Start(r.start))
            .map_err(|e| e.to_string())?;
        let mut buf = vec![0; (r.end - r.start) as usize];
        std::io::Read::read_exact(&mut self.file, &mut buf).map_err(|e| e.to_string())?;
        Ok(buf)
    }
}

pub struct Response {
    pub status: u16,
    pub etag: Option<String>,
    pub body: Vec<u8>,
}

/// The callback must enforce the request's length limit while receiving
/// bytes. For HTTP, translate start..end to Range: bytes=start-(end-1).
pub struct RangeSource<F> {
    fetch: F,
    tag: Option<String>,
    changed: bool,
}

impl<F: FnMut(Range<u64>) -> Result<Response, String>> RangeSource<F> {
    pub fn new(fetch: F) -> Self {
        Self::with_etag(fetch, "")
    }

    /// Pin a validator already observed when the header was fetched.
    pub fn with_etag(fetch: F, etag: &str) -> Self {
        let tag = etag.trim();
        Self {
            fetch,
            tag: (!tag.is_empty()).then(|| tag.to_owned()),
            changed: false,
        }
    }

    pub fn etag(&self) -> Option<&str> {
        self.tag.as_deref()
    }
}

impl<F: FnMut(Range<u64>) -> Result<Response, String>> Source for RangeSource<F> {
    fn read(&mut self, range: Range<u64>, allow_short: bool) -> Result<Vec<u8>, String> {
        if self.changed {
            return Err("archive ETag changed, reopen the archive".into());
        }
        let len = requested(&range, allow_short)?;
        let Response { status, etag, body } = (self.fetch)(range.clone())?;
        let size = body.len() as u64;
        if !crate::tile_plan::valid_response(status, size, len, allow_short) {
            return Err(format!(
                "HTTP {status}, {size} bytes for {}-{}",
                range.start,
                range.end - 1
            ));
        }
        // Some mirrors omit ETags. An absent or blank header cannot
        // supersede a validator supplied by a previous response.
        if let Some(tag) = etag.as_deref().map(str::trim).filter(|t| !t.is_empty()) {
            match self.tag.as_deref() {
                None => self.tag = Some(tag.to_owned()),
                Some(old) if old != tag => {
                    self.changed = true;
                    self.tag = None;
                    return Err("archive ETag changed, reopen the archive".into());
                }
                _ => {}
            }
        }
        Ok(body)
    }

    fn valid(&self) -> bool {
        !self.changed
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn check_local(source: &mut dyn Source, bytes: &[u8]) {
        assert_eq!(source.read(0..16384, true).unwrap(), bytes);
        assert_eq!(source.read(127..130, false).unwrap(), bytes[127..130]);
        assert_eq!(source.read(8..16, false).unwrap(), bytes[8..16]);
        assert!(source.read(0..16384, false).is_err());
        assert!(source.read(1..16384, true).is_err());
        assert!(source.read(u64::MAX - 1..u64::MAX, false).is_err());
    }

    #[test]
    fn slice_and_file_follow_the_same_bounds() {
        use std::io::Write;
        let bytes: Vec<u8> = (0..=255).collect();
        check_local(&mut bytes.as_slice(), &bytes);
        assert!((&bytes[..126]).read(0..16384, true).is_err());
        assert_eq!((&bytes[..127]).read(0..16384, true).unwrap(), bytes[..127]);
        let path = std::env::temp_dir().join(format!("earth-map-bytes-{}", std::process::id()));
        let mut writer = File::create_new(&path).unwrap();
        writer.write_all(&bytes).unwrap();
        let mut file = FileSource::open(&path).unwrap();
        check_local(&mut file, &bytes);
        writer.set_len(128).unwrap();
        assert!(file.read(127..130, false).is_err());
        drop(writer);
        drop(file);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn invalid_requests_never_fetch() {
        let mut remote = RangeSource::new(|_| panic!("invalid request reached the network"));
        let reversed = Range { start: 41, end: 40 };
        for r in [reversed, 0..0, 0..MAX_READ + 1, 0..u64::MAX] {
            assert!(remote.read(r, false).is_err());
        }
        assert!(remote.read(0..126, true).is_err());
        assert!(remote.read(1..200, true).is_err());
        assert!(remote.valid());
    }

    fn response(status: u16, n: usize, tag: Option<&str>) -> Response {
        Response {
            status,
            etag: tag.map(str::to_owned),
            body: vec![7; n],
        }
    }

    #[test]
    fn exact_http_body_except_for_short_header() {
        let mut attempts = [
            Err("unavailable".into()),
            Ok(response(200, 128, Some("bad"))),
            Ok(response(206, 129, Some("bad"))),
            Ok(response(206, 126, Some("bad"))),
            Ok(response(206, 127, Some("bad"))),
            Ok(response(206, 127, Some("good"))),
        ]
        .into_iter();
        let mut source = RangeSource::new(|r| {
            assert_eq!(r, 0..128);
            attempts.next().unwrap()
        });
        for allow in [true, true, true, true, false] {
            assert!(source.read(0..128, allow).is_err());
            assert_eq!(source.etag(), None);
            assert!(source.valid());
        }
        assert_eq!(source.read(0..128, true).unwrap().len(), 127);
        assert_eq!(source.etag(), Some("good"));
    }

    #[test]
    fn changed_archive_cannot_reuse_cached_directories() {
        let mut tags = [Some("  \"abc\" "), None, Some("  "), Some("\"def\"")].into_iter();
        let mut source = RangeSource::new(|r| {
            assert_eq!(r, 1024..1027);
            Ok(response(206, 3, tags.next().unwrap()))
        });
        for _ in 0..3 {
            assert_eq!(source.read(1024..1027, false).unwrap(), [7; 3]);
            assert_eq!(source.etag(), Some("\"abc\""));
        }
        for _ in 0..2 {
            assert!(source.read(1024..1027, false).unwrap_err().contains("ETag"));
            assert!(!source.valid());
            assert_eq!(source.etag(), None);
        }
        let mut cached = RangeSource::with_etag(|_| Ok(response(206, 3, Some("new"))), "old");
        assert!(cached.read(0..3, false).is_err());
        assert!(!cached.valid());
    }
}
