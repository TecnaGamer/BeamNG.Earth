//! Borrow the input until an existing tile needs an owned copy.
const HEADER: usize = 16;

pub(super) struct Pack<'a> {
    pub z: u8,
    pub x: u32,
    pub y: u32,
    pub k: u8,
    table: &'a [u8],
    body: &'a [u8],
}

fn word(bytes: &[u8]) -> u32 {
    u32::from_le_bytes(bytes[..4].try_into().unwrap())
}

impl<'a> Pack<'a> {
    pub fn read(data: &'a [u8]) -> Result<Self, &'static str> {
        let (head, rest) = data.split_at_checked(HEADER).ok_or("short pack")?;
        let k = head[5];
        if &head[..5] != b"BNGP\x01" || k > 6 {
            return Err("not a pack");
        }
        let (table, body) = rest
            .split_at_checked(8 << (2 * k))
            .ok_or("short pack table")?;
        Ok(Self {
            z: head[6],
            x: word(&head[8..]),
            y: word(&head[12..]),
            k,
            table,
            body,
        })
    }
    pub fn tiles(&self) -> impl Iterator<Item = Result<(usize, &'a [u8]), &'static str>> + '_ {
        self.table
            .chunks_exact(8)
            .enumerate()
            .filter_map(|(index, entry)| {
                let size = word(&entry[4..]) as usize;
                if size == 0 {
                    return None;
                }
                let start = word(entry) as usize;
                Some(
                    self.body
                        .get(start..)
                        .and_then(|tail| tail.get(..size))
                        .map(|tile| (index, tile))
                        .ok_or("tile past the pack's end"),
                )
            })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sparse_overlap() {
        let mut data = b"BNGP\x01\x01\x08\xff\x05\0\0\0\x04\0\0\0".to_vec();
        for v in [0, 3, u32::MAX, 0, 0, 0, 2, 4] {
            data.extend(v.to_le_bytes());
        }
        data.extend(b"abc123");
        let pack = Pack::read(&data).unwrap();
        assert_eq!((pack.z, pack.x, pack.y, pack.k), (8, 5, 4, 1));
        assert_eq!(
            pack.tiles().collect::<Result<Vec<_>, _>>().unwrap(),
            [(0, &b"abc"[..]), (3, &b"c123"[..])]
        );
        for cut in 0..data.len() {
            match Pack::read(&data[..cut]) {
                Err(s) => assert_eq!(
                    s,
                    if cut < 16 {
                        "short pack"
                    } else {
                        "short pack table"
                    }
                ),
                Ok(p) => assert!(p.tiles().any(|t| t.is_err())),
            }
        }
        data[5] = 7;
        assert_eq!(Pack::read(&data).err(), Some("not a pack"));
    }
    #[test]
    fn invalid_region() {
        let mut data = b"BNGP\x01\0\x01\0\0\0\0\0\0\0\0\0".to_vec();
        data.extend([255; 8]);
        assert_eq!(
            Pack::read(&data).unwrap().tiles().next(),
            Some(Err("tile past the pack's end"))
        );
    }
}
