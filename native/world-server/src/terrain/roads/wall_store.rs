//! Cache codec for the building-wall segment array. Read one complete
//! NumPy file. Coordinates, including signed zero, retain their raw bits.
//! The spatial index validates geometry separately before using a segment.
use std::io::{self, Read, Write};

const MAX_HEADER: usize = 4096;
const ROW: usize = 16;
const CHUNK: usize = 512;

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

/// Only the literal subset needed by wall arrays. No evaluation, nested
/// dtype descriptions, string escapes or arbitrary Python expressions.
struct Header<'a>(&'a str);

impl<'a> Header<'a> {
    fn space(&mut self) {
        self.0 = self.0.trim_start_matches([' ', '\t']);
    }

    fn take(&mut self, token: &str) -> Option<()> {
        self.space();
        self.0 = self.0.strip_prefix(token)?;
        Some(())
    }

    fn quoted(&mut self) -> Option<&'a str> {
        self.space();
        let quote = self.0.chars().next().filter(|&c| c == '\'' || c == '"')?;
        let (value, rest) = self.0.strip_prefix(quote)?.split_once(quote)?;
        self.0 = rest;
        Some(value)
    }

    fn shape(&mut self) -> Option<usize> {
        self.take("(")?;
        self.space();
        let digits = self.0.find(|c: char| !c.is_ascii_digit())?;
        let (rows, rest) = self.0.split_at(digits);
        if rows.len() > 1 && rows.starts_with('0') {
            return None;
        }
        self.0 = rest;
        self.take(",")?;
        self.take("4")?;
        let _ = self.take(",");
        self.take(")")?;
        rows.parse().ok()
    }

    fn rows(mut self) -> Option<usize> {
        let (mut dtype, mut order, mut rows) = (false, false, None);
        self.take("{")?;
        for i in 0..3 {
            if i > 0 {
                self.take(",")?;
            }
            let key = self.quoted()?;
            self.take(":")?;
            match key {
                "descr" if !dtype && self.quoted()? == "<f4" => dtype = true,
                "fortran_order" if !order => {
                    self.take("False")?;
                    order = true;
                }
                "shape" if rows.is_none() => rows = Some(self.shape()?),
                _ => return None,
            }
        }
        let _ = self.take(",");
        self.take("}")?;
        if self.0.trim_end_matches(' ').is_empty() {
            rows
        } else {
            None
        }
    }
}

fn row_count(reader: &mut impl Read) -> io::Result<usize> {
    let mut prefix = [0; 8];
    reader.read_exact(&mut prefix)?;
    if &prefix[..6] != b"\x93NUMPY" || prefix[7] != 0 {
        return Err(invalid("invalid wall array prefix"));
    }
    let (base, size) = match prefix[6] {
        1 => {
            let mut len = [0; 2];
            reader.read_exact(&mut len)?;
            (10, usize::from(u16::from_le_bytes(len)))
        }
        2 | 3 => {
            let mut len = [0; 4];
            reader.read_exact(&mut len)?;
            (12, u32::from_le_bytes(len) as usize)
        }
        _ => return Err(invalid("unsupported wall array version")),
    };
    // Contemporary NumPy pads to 64 bytes. Old files used 16 bytes.
    if size > MAX_HEADER || !(base + size).is_multiple_of(16) {
        return Err(invalid("invalid wall array header size"));
    }
    let mut bytes = [0; MAX_HEADER];
    reader.read_exact(&mut bytes[..size])?;
    let text = std::str::from_utf8(&bytes[..size])
        .ok()
        .and_then(|s| s.strip_suffix('\n'))
        .ok_or_else(|| invalid("invalid wall array header"))?;
    Header(text)
        .rows()
        .ok_or_else(|| invalid("expected C-order <f4 wall array with four columns"))
}

/// Accept NPY 1.0, 2.0 or 3.0. The caller sets the maximum rows allowed
/// for one cell. A truncated file never reserves based on its header alone.
pub fn read(mut reader: impl Read, max_segments: usize) -> io::Result<Vec<[f32; 4]>> {
    let n = row_count(&mut reader)?;
    if n > max_segments || n > isize::MAX as usize / ROW {
        return Err(invalid("wall segment count exceeds limit"));
    }
    let mut out = Vec::new();
    let mut bytes = [0; CHUNK * ROW];
    while out.len() < n {
        let count = (n - out.len()).min(CHUNK);
        let chunk = &mut bytes[..count * ROW];
        reader.read_exact(chunk)?;
        if out.len() + count > out.capacity() {
            let capacity = n.min((2 * out.capacity()).max(CHUNK));
            out.try_reserve_exact(capacity - out.len()).map_err(|_| {
                io::Error::new(io::ErrorKind::OutOfMemory, "wall segment allocation failed")
            })?;
        }
        for row in chunk.as_chunks::<ROW>().0 {
            let words = row.as_chunks::<4>().0;
            out.push(std::array::from_fn(|i| f32::from_le_bytes(words[i])));
        }
    }
    match reader.read_exact(&mut [0]) {
        Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => Ok(out),
        Err(e) => Err(e),
        Ok(()) => Err(invalid("trailing data after wall array")),
    }
}

/// Write the same 128-byte NPY 1.0 header as np.save for this shape.
pub fn write(mut writer: impl Write, segments: &[[f32; 4]]) -> io::Result<()> {
    let mut header = [b' '; 128];
    header[..10].copy_from_slice(b"\x93NUMPY\x01\x00\x76\x00");
    write!(
        &mut header[10..127],
        "{{'descr': '<f4', 'fortran_order': False, 'shape': ({}, 4), }}",
        segments.len()
    )?;
    header[127] = b'\n';
    writer.write_all(&header)?;
    let mut bytes = [0; CHUNK * ROW];
    for rows in segments.chunks(CHUNK) {
        let chunk = &mut bytes[..rows.len() * ROW];
        for (word, value) in chunk
            .as_chunks_mut::<4>()
            .0
            .iter_mut()
            .zip(rows.as_flattened())
        {
            *word = value.to_le_bytes();
        }
        writer.write_all(chunk)?;
    }
    writer.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn header(major: u8, dict: &str) -> Vec<u8> {
        let mut data = vec![b' '; 128];
        data[..8].copy_from_slice(b"\x93NUMPY\x01\0");
        data[6] = major;
        let start = if major == 1 {
            data[8..10].copy_from_slice(&118u16.to_le_bytes());
            10
        } else {
            data[8..12].copy_from_slice(&116u32.to_le_bytes());
            12
        };
        data[start..start + dict.len()].copy_from_slice(dict.as_bytes());
        data[127] = b'\n';
        data
    }

    #[test]
    fn byte_exact_across_chunks() {
        let bits = [0x80000000, 0x7f800000, 0x7fa00001, 1];
        let rows = vec![bits.map(f32::from_bits); 2 * CHUNK + 1];
        let mut file = Vec::new();
        write(&mut file, &rows).unwrap();
        assert_eq!(
            &file[..128],
            header(
                1,
                "{'descr': '<f4', 'fortran_order': False, 'shape': (1025, 4), }"
            )
        );
        assert_eq!(file.len(), 128 + rows.len() * ROW);
        let restored = read(file.as_slice(), rows.len()).unwrap();
        assert!(restored.iter().all(|r| r.map(f32::to_bits) == bits));
        assert!(read(file.as_slice(), rows.len() - 1).is_err());
    }

    #[test]
    fn versions_and_permuted_fields() {
        for version in 1..=3 {
            let file = header(
                version,
                r#"{"shape": (0, 4,), 'fortran_order':False, "descr":"<f4"}"#,
            );
            assert!(read(file.as_slice(), 0).unwrap().is_empty());
        }
    }

    #[test]
    fn reject_untrusted_headers() {
        for dict in [
            "{'descr': '<f4', 'descr': '<f4', 'shape': (0,4)}",
            "{'descr': '<f4', 'fortran_order': False, 'shape': (0,4), 'extra': 1}",
            "{'descr': '>f4', 'fortran_order': False, 'shape': (0,4)}",
            "{'descr': '|O', 'fortran_order': False, 'shape': (0,4)}",
            "{'descr': '<f4', 'fortran_order': True, 'shape': (0,4)}",
            "{'descr': '<f4', 'fortran_order': False, 'shape': (0,4,1)}",
            "{'descr': '<f4', 'fortran_order': False, 'shape': (-1,4)}",
            "{'descr': '<f4', 'fortran_order': False, 'shape': (18446744073709551615,4)}",
            "{'descr': '<f4', 'fortran_order': False, 'shape': (0,4)} # comment",
        ] {
            let data = header(1, dict);
            assert_eq!(
                read(data.as_slice(), usize::MAX).unwrap_err().kind(),
                io::ErrorKind::InvalidData
            );
        }
        let mut huge = header(2, "{}");
        huge[8..12].copy_from_slice(&u32::MAX.to_le_bytes());
        assert_eq!(
            read(huge.as_slice(), 1).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    #[test]
    fn exact_payload_and_prefix_required() {
        let mut data = Vec::new();
        write(&mut data, &[[1., 2., 3., 4.]]).unwrap();
        for end in 0..data.len() {
            assert!(read(&data[..end], 1).is_err());
        }
        for i in [0, 6, 7, 8, 127] {
            let mut bad = data.clone();
            bad[i] ^= 1;
            assert!(read(bad.as_slice(), 1).is_err());
        }
        data.push(0);
        assert!(read(data.as_slice(), 1).is_err());
    }
}
