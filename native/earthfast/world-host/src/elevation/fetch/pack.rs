//! Tile packs and the index of the packs that exist, as server/tilepack.py
//! reads them. Both are untrusted: refuse what Python refuses.

use crate::elevation::mirror::Key;

/// The deepest zoom that the packs of Mapterhorn hold.
pub(super) const MAX_ZOOM: u32 = 12;
/// Bytes of a pack, and of its tiles as files: 64 tiles of 512 x 512 x 3 bytes
/// are 48 MiB without compression.
pub(super) const LIMIT: usize = 64 << 20;

/// Zoom of the tiles, and x and y of the pack at `side` zooms above it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(super) struct Pack {
    pub zoom: u32,
    pub x: i64,
    pub y: i64,
}

/// A pack holds 8 x 8 tiles, or the whole zoom where that has fewer.
fn side(zoom: u32) -> u32 {
    zoom.min(3)
}

impl Pack {
    pub(super) fn of((zoom, x, y): Key) -> Self {
        let k = side(zoom);
        Self {
            zoom,
            x: x >> k,
            y: y >> k,
        }
    }

    /// Row by row from the north-west tile, the order of the table.
    pub(super) fn tiles(self) -> impl Iterator<Item = Key> {
        let k = side(self.zoom);
        (0..1i64 << (2 * k)).map(move |i| {
            let (row, column) = (i >> k, i & ((1 << k) - 1));
            (self.zoom, (self.x << k) + column, (self.y << k) + row)
        })
    }

    pub(super) fn path(self) -> String {
        format!("{}/{}/{}.bngp", self.zoom, self.x, self.y)
    }

    /// The bytes of each tile of this pack. An empty one does not exist.
    pub(super) fn read(self, data: &[u8]) -> Result<Vec<(Key, &[u8])>, &'static str> {
        let (own, k, tiles) = parse(data)?;
        if (own, k) != (self, side(self.zoom)) {
            return Err("another pack than the one asked for");
        }
        // Equal tiles share their bytes in a pack, but each is a file here: a
        // small pack must not become gigabytes.
        if tiles.iter().map(|tile| tile.len()).sum::<usize>() > LIMIT {
            return Err("more tiles than a pack can hold");
        }
        Ok(self.tiles().zip(tiles).collect())
    }
}

fn word(data: &[u8], at: usize) -> Option<u32> {
    let bytes = data.get(at..at + 4)?;
    Some(u32::from_le_bytes(bytes.try_into().ok()?))
}

fn parse(data: &[u8]) -> Result<(Pack, u32, Vec<&[u8]>), &'static str> {
    const HEAD: usize = 16;
    let (Some(x), Some(y)) = (word(data, 8), word(data, 12)) else {
        return Err("short pack");
    };
    let (k, zoom) = (u32::from(data[5]), u32::from(data[6]));
    if !data.starts_with(b"BNGP\x01") || k > 6 {
        return Err("not a pack");
    }
    let count = 1usize << (2 * k);
    let Some((table, body)) = data[HEAD..].split_at_checked(8 * count) else {
        return Err("short pack table");
    };
    let mut tiles = Vec::with_capacity(count);
    for row in 0..count {
        let offset = word(table, 8 * row).unwrap_or(0) as u64;
        let len = word(table, 8 * row + 4).unwrap_or(0) as u64;
        // The offset of an empty tile means nothing.
        tiles.push(if len == 0 {
            &[][..]
        } else if offset + len > body.len() as u64 {
            return Err("tile past the pack's end");
        } else {
            &body[offset as usize..(offset + len) as usize]
        });
    }
    let own = Pack {
        zoom,
        x: x.into(),
        y: y.into(),
    };
    Ok((own, k, tiles))
}

/// A bitmap of the packs of each zoom. The index has its own pack size.
pub(super) struct Index {
    data: Vec<u8>,
    k: u32,
    max_zoom: u32,
}

impl Index {
    const HEAD: usize = 8;

    pub(super) fn parse(data: Vec<u8>) -> Result<Self, &'static str> {
        if data.len() < Self::HEAD {
            return Err("short index");
        }
        let (k, max_zoom) = (u32::from(data[5]), u32::from(data[6]));
        if !data.starts_with(b"BNGI\x01") || k > 6 || max_zoom > 20 {
            return Err("not a pack index");
        }
        let index = Self { data, k, max_zoom };
        if index.data.len() as u64 != index.start(max_zoom + 1) {
            return Err("index of the wrong size");
        }
        Ok(index)
    }

    fn grid(&self, zoom: u32) -> u64 {
        1 << zoom.saturating_sub(self.k)
    }

    /// Where the bitmap of a zoom starts. Each one starts on a byte.
    fn start(&self, zoom: u32) -> u64 {
        let sizes = (0..zoom).map(|z| (self.grid(z) * self.grid(z)).div_ceil(8));
        Self::HEAD as u64 + sizes.sum::<u64>()
    }

    /// False for a zoom or a place that the index does not reach.
    pub(super) fn has(&self, pack: Pack) -> bool {
        if pack.zoom > self.max_zoom {
            return false;
        }
        let n = self.grid(pack.zoom);
        let (Ok(x), Ok(y)) = (u64::try_from(pack.x), u64::try_from(pack.y)) else {
            return false;
        };
        if x >= n || y >= n {
            return false;
        }
        let bit = y * n + x;
        let byte = self.data.get((self.start(pack.zoom) + bit / 8) as usize);
        byte.is_some_and(|b| b >> (bit % 8) & 1 == 1)
    }
}

/// The writers of tilepack.py, for the tests of this folder.
#[cfg(test)]
pub(super) mod made {
    use super::*;

    pub(in super::super) fn pack<'a>(
        pack: Pack,
        tile: impl Fn(usize) -> Option<&'a [u8]>,
    ) -> Vec<u8> {
        sized(pack, side(pack.zoom), tile)
    }

    pub(super) fn sized<'a>(
        pack: Pack,
        k: u32,
        tile: impl Fn(usize) -> Option<&'a [u8]>,
    ) -> Vec<u8> {
        let mut data = b"BNGP\x01".to_vec();
        data.extend([k as u8, pack.zoom as u8, 0]);
        data.extend((pack.x as u32).to_le_bytes());
        data.extend((pack.y as u32).to_le_bytes());
        let mut body: Vec<u8> = Vec::new();
        for i in 0..1 << (2 * k) {
            let bytes = tile(i).unwrap_or(b"");
            data.extend((body.len() as u32).to_le_bytes());
            data.extend((bytes.len() as u32).to_le_bytes());
            body.extend(bytes);
        }
        data.extend(body);
        data
    }

    /// An index with packs of 8 x 8 tiles.
    pub(in super::super) fn index(max_zoom: u32, packs: &[Pack]) -> Vec<u8> {
        let mut index = Index {
            data: Vec::new(),
            k: 3,
            max_zoom,
        };
        index.data = vec![0; index.start(max_zoom + 1) as usize];
        index.data[..5].copy_from_slice(b"BNGI\x01");
        index.data[5..7].copy_from_slice(&[3, max_zoom as u8]);
        for pack in packs {
            let bit = pack.y as u64 * index.grid(pack.zoom) + pack.x as u64;
            let at = index.start(pack.zoom) + bit / 8;
            index.data[at as usize] |= 1 << (bit % 8);
        }
        index.data
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    // The expected values were made with server/tilepack.py of dev c329067d
    // (build, parse, index_build, index_check, index_has, pack_of, path).
    const SMALL: &str = "424e475001010c00090900002e060000000000000a0000000a000000000000000a00\
                         0000000000000a000000020000006e6f7274682d776573747365";
    const INDEX: &str = "424e47490103050001000001020018";

    fn hex(text: &str) -> Vec<u8> {
        let digit = |i| u8::from_str_radix(&text[i..i + 2], 16).unwrap();
        (0..text.len()).step_by(2).map(digit).collect()
    }

    const fn at(zoom: u32, x: i64, y: i64) -> Pack {
        Pack { zoom, x, y }
    }

    /// Changed bytes (position, value, accepted), cuts (length, accepted).
    fn judge(
        good: &[u8],
        ok: fn(&[u8]) -> bool,
        edits: &[(usize, u8, bool)],
        cuts: &[(usize, bool)],
    ) {
        for &(at, byte, expected) in edits {
            let mut data = good.to_vec();
            data[at] = byte;
            assert_eq!(ok(&data), expected, "byte {at} = {byte}");
        }
        for &(len, expected) in cuts {
            assert_eq!(ok(&good[..len]), expected, "{len} bytes");
        }
    }

    #[test]
    fn a_pack_reads_as_in_python() {
        let small = hex(SMALL);
        let (own, k, tiles) = parse(&small).unwrap();
        assert_eq!((own, k), (at(12, 2313, 1582), 1));
        assert_eq!(tiles, [&b"north-west"[..], b"", b"", b"se"]);
        judge(
            &small,
            |b| parse(b).is_ok(),
            &[
                (0, 0, false),
                (4, 2, false),
                (5, 0, true),
                (5, 2, false),
                (5, 7, false),
                (6, 255, true),
                (7, 9, true),
                (16, 2, true),
                (16, 3, false),
                (20, 13, false),
                (20, 12, true),
                (24, 255, true),
                (40, 11, false),
                (43, 255, false),
                (47, 1, false),
            ],
            &[
                (0, false),
                (15, false),
                (16, false),
                (47, false),
                (48, false),
                (59, false),
                (60, true),
            ],
        );
        // Bytes after the last tile, and the largest pack size.
        assert!(parse(&[&small[..], b"x"].concat()).is_ok());
        assert!(parse(&made::sized(at(12, 1, 1), 6, |_| None)).is_ok());
        assert!(parse(&made::sized(at(12, 1, 1), 7, |_| None)).is_err());
    }

    #[test]
    fn a_pack_must_be_the_one_asked_for() {
        let bodies: Vec<Vec<u8>> = (0..64u8).map(|i| vec![i; usize::from(i) + 1]).collect();
        let tile = |i: usize| (!i.is_multiple_of(5)).then(|| &bodies[i][..]);
        let pack = at(10, 72, 49);
        let data = made::pack(pack, tile);
        assert_eq!(
            format!("{:x}", Sha256::digest(&data)),
            "40f262cf080fc3dc4037a33326c189554adc6b29291fd59cffefe45144e1e7f0"
        );
        let tiles = pack.read(&data).unwrap();
        assert_eq!(tiles.len(), 64);
        assert_eq!(tiles[0], ((10, 576, 392), &b""[..]));
        assert_eq!(tiles[19], ((10, 579, 394), &bodies[19][..]));
        for other in [at(11, 72, 49), at(10, 73, 49), at(10, 72, 48)] {
            assert!(other.read(&data).is_err());
        }
        // The right place with another pack size.
        assert!(pack.read(&made::sized(pack, 2, tile)).is_err());
        assert!(at(12, 2313, 1582).read(&hex(SMALL)).is_err());
    }

    /// A pack whose 64 tiles are all the same bytes, as tools/build_mt_packs.py
    /// writes the sea.
    fn shared(pack: Pack, len: usize) -> Vec<u8> {
        let mut data = made::pack(pack, |i| (i == 0).then_some(&[7; 9][..]));
        data.truncate(16 + 8 * 64);
        for row in data[16..].chunks_mut(8) {
            row[..4].fill(0);
            row[4..].copy_from_slice(&(len as u32).to_le_bytes());
        }
        data.resize(data.len() + len, 7);
        data
    }

    #[test]
    fn equal_tiles_share_their_bytes_up_to_the_limit() {
        let pack = at(10, 72, 49);
        let sea = shared(pack, 5000);
        let tiles = pack.read(&sea).unwrap();
        assert_eq!(tiles.len(), 64);
        assert!(tiles.iter().all(|(_, tile)| *tile == [7; 5000]));
        // 1 MiB each is the limit.
        assert!(pack.read(&shared(pack, LIMIT / 64)).is_ok());
        let large = shared(pack, LIMIT / 64 + 1);
        assert!(parse(&large).is_ok(), "as in Python");
        assert_eq!(pack.read(&large), Err("more tiles than a pack can hold"));
    }

    #[test]
    fn tiles_and_packs_name_each_other() {
        for (key, pack, i, path) in [
            ((0, 0, 0), at(0, 0, 0), 0, "0/0/0.bngp"),
            ((1, 1, 0), at(1, 0, 0), 1, "1/0/0.bngp"),
            ((2, 3, 1), at(2, 0, 0), 7, "2/0/0.bngp"),
            ((3, 5, 6), at(3, 0, 0), 53, "3/0/0.bngp"),
            ((10, 579, 394), at(10, 72, 49), 19, "10/72/49.bngp"),
            ((12, 2316, 1579), at(12, 289, 197), 28, "12/289/197.bngp"),
        ] {
            assert_eq!(Pack::of(key), pack);
            assert_eq!(pack.path(), path);
            assert_eq!(pack.tiles().nth(i), Some(key));
            assert_eq!(pack.tiles().count(), 1 << (2 * key.0.min(3)));
        }
    }

    #[test]
    fn an_index_reads_as_in_python() {
        let packs = [
            at(0, 0, 0),
            at(3, 0, 0),
            at(4, 1, 0),
            at(5, 3, 2),
            at(5, 0, 3),
        ];
        let data = made::index(5, &packs);
        assert_eq!(data, hex(INDEX));
        judge(
            &data,
            |b| Index::parse(b.to_vec()).is_ok(),
            &[
                (0, 0, false),
                (4, 0, false),
                (5, 2, false),
                (5, 7, false),
                (6, 4, false),
                (6, 21, false),
                (7, 1, true),
                (8, 0, true),
            ],
            &[(0, false), (7, false), (8, false), (14, false), (15, true)],
        );
        assert!(Index::parse([&data[..], b"x"].concat()).is_err());
        let index = Index::parse(data).unwrap();
        for (pack, expected) in [
            (at(0, 0, 0), true),
            (at(0, 1, 0), false),
            (at(1, 0, 0), false),
            (at(3, 0, 0), true),
            (at(4, 1, 0), true),
            (at(4, 0, 1), false),
            (at(5, 3, 2), true),
            (at(5, 2, 3), false),
            (at(5, 0, 3), true),
            (at(5, 4, 0), false),
            (at(5, -1, 1), false),
            (at(6, 0, 0), false),
        ] {
            assert_eq!(index.has(pack), expected, "{pack:?}");
        }
        // An index of single tiles: only 1/1/0 exists.
        let single = Index::parse(hex("424e4749010001000002")).unwrap();
        let found = [(0, 0), (1, 0), (0, 1), (1, 1)].map(|(x, y)| single.has(at(1, x, y)));
        assert_eq!(found, [false, true, false, false]);
    }

    #[test]
    fn an_index_of_a_whole_release_has_the_size_of_the_real_one() {
        let packs = [
            at(12, 289, 197),
            at(12, 511, 511),
            at(10, 72, 49),
            at(0, 0, 0),
        ];
        let data = made::index(MAX_ZOOM, &packs);
        assert_eq!(data.len(), 43703);
        assert_eq!(
            format!("{:x}", Sha256::digest(&data)),
            "de1ad3a217d85919df719be196c1c153e3794c75d3fef470d4e09d1cb3b48f75"
        );
        let index = Index::parse(data).unwrap();
        assert!(packs.iter().all(|&p| index.has(p)));
        assert!(!index.has(at(12, 289, 198)));
    }
}
