//! Read the south-first height and material planes of a local Torque v9 block.
use std::io::{self, Read, Seek, SeekFrom};

// The largest game block is 2048². Accept up to twice that width for tools.
// A corrupt side or file length must never drive an unbounded allocation.
pub const MAX_FILE: u64 = 5 + 3 * 4096 * 4096 + 4 + 256 * 256;

#[derive(Debug)]
pub enum Error {
    Io(io::Error),
    Header(usize, usize),
    Shape(usize, usize),
    Odd,
    Step,
    Name,
    Utf8(Vec<u8>, std::str::Utf8Error),
    Limit,
}

impl From<io::Error> for Error {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}

fn word(data: &[u8], offset: usize) -> Result<usize, Error> {
    let bytes = data
        .get(offset..offset + 4)
        .ok_or(Error::Header(offset, data.len()))?;
    Ok(u32::from_le_bytes(bytes.try_into().unwrap()) as usize)
}

fn side(data: &[u8]) -> Result<usize, Error> {
    let n = word(data, 1)?;
    if n > 4096 {
        return Err(Error::Limit);
    }
    Ok(n)
}

pub struct Sample {
    pub side: usize,
    pub indices: Vec<isize>,
    pub heights: Vec<f64>,
}

pub fn sample(
    mut file: impl Read + Seek,
    len: usize,
    base: f64,
    maximum: f64,
    step: isize,
) -> Result<Sample, Error> {
    if len < 5 {
        return Err(Error::Header(1, len));
    }
    let mut header = [0; 5];
    file.read_exact(&mut header)?;
    let n = side(&header)?;
    if len - 5 < 2 * n * n {
        if (len - 5) % 2 == 1 {
            return Err(Error::Odd);
        }
        return Err(Error::Shape((len - 5) / 2, n));
    }
    let mut row = vec![0; 2 * n];
    gather(n, maximum, step, |y, cols, heights, scale| {
        if y != 0 && step != 1 {
            file.seek(SeekFrom::Start((5 + 2 * n * y) as u64))?;
        }
        file.read_exact(&mut row)?;
        for &x in cols {
            let col = 2 * x as usize;
            let q = u16::from_le_bytes([row[col], row[col + 1]]);
            heights.push(base + f64::from(q) * scale);
        }
        Ok(())
    })
}

/// A resident block can feed the same winter lookup before publication.
/// Take samples directly from the quantized grid, including its rounded
/// base, so the answer agrees with reading the game file after eviction.
pub fn resident(block: &super::resident::Block, step: isize) -> Result<Sample, Error> {
    use super::Grid;
    let n = block.shape().0;
    gather(n, block.max_height, step, |y, cols, heights, scale| {
        let row = &block.samples()[y * n..(y + 1) * n];
        heights.extend(
            cols.iter()
                .map(|&x| block.base + f64::from(row[x as usize]) * scale),
        );
        Ok(())
    })
}

fn gather(
    n: usize,
    maximum: f64,
    step: isize,
    mut read: impl FnMut(usize, &[isize], &mut Vec<f64>, f64) -> Result<(), Error>,
) -> Result<Sample, Error> {
    if step == 0 {
        return Err(Error::Step);
    }
    let indices: Vec<_> = if step < 0 {
        Vec::new()
    } else {
        (0..n as isize).step_by(step as usize).collect()
    };
    let mut heights = Vec::with_capacity(indices.len() * indices.len());
    let scale = maximum / 65536.;
    for &y in &indices {
        read(y as usize, &indices, &mut heights, scale)?;
    }
    Ok(Sample {
        side: n,
        indices,
        heights,
    })
}

pub struct Layers {
    pub side: usize,
    pub offset: usize,
    pub global: Vec<u8>,
    pub local: [u8; 256],
}

pub fn layers(data: &[u8], materials: &[String], dirt: u8, hole: u8) -> Result<Layers, Error> {
    let n = side(data)?;
    let offset = 5 + 2 * n * n;
    let end = offset + n * n;
    if end > data.len() {
        return Err(Error::Shape(data.len().saturating_sub(offset), n));
    }
    let count = word(data, end)?;
    if count > 256 || materials.len() > 256 {
        return Err(Error::Limit);
    }
    let mut global = [hole; 256];
    let mut local = [hole; 256];
    let mut pos = end + 4;
    for (i, slot) in global[..count].iter_mut().enumerate() {
        let len = *data.get(pos).ok_or(Error::Name)? as usize;
        pos += 1;
        // Like the original bytes slice, a final short name ends at EOF.
        let bytes = &data[pos..(pos + len).min(data.len())];
        let name = std::str::from_utf8(bytes).map_err(|e| Error::Utf8(bytes.to_vec(), e))?;
        pos += len;
        *slot = materials
            .iter()
            .position(|m| m == name)
            .map_or(dirt, |j| j as u8);
        local[*slot as usize] = i as u8;
    }
    Ok(Layers {
        side: n,
        offset,
        global: data[offset..end]
            .iter()
            .map(|&i| global[i as usize])
            .collect(),
        local,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn fixture() -> Vec<u8> {
        let mut data = vec![9, 3, 0, 0, 0];
        for value in 0u16..9 {
            data.extend(value.to_le_bytes());
        }
        data.extend([0, 1, 2, 3, 4, 255, 1, 254, 0]);
        data.extend([4, 0, 0, 0]);
        data.extend(b"\x01x\x01B\x01y\x01A");
        data
    }

    #[test]
    fn sparse_south_first_without_material_plane() {
        let data = fixture();
        let plane = &data[..23];
        let got = sample(Cursor::new(plane), plane.len(), -2., 32768., 2).unwrap();
        assert_eq!(got.side, 3);
        assert_eq!(got.indices, [0, 2]);
        assert_eq!(got.heights, [-2., -1., 1., 2.]);
        assert!(matches!(
            sample(Cursor::new(plane), plane.len(), 0., 1., 0),
            Err(Error::Step)
        ));
        assert!(matches!(
            sample(Cursor::new(plane), 20, 0., 1., 16),
            Err(Error::Odd)
        ));
    }

    #[test]
    fn unknown_layers_fall_back_to_dirt_and_keep_last_alias() {
        let data = fixture();
        let got = layers(&data, &["A".into(), "B".into(), "dirt".into()], 2, 255).unwrap();
        assert_eq!((got.side, got.offset), (3, 23));
        assert_eq!(got.global, [2, 1, 2, 0, 255, 255, 1, 255, 2]);
        assert_eq!(&got.local[..4], &[3, 1, 2, 255]);
    }

    #[test]
    fn reject_short_and_oversized_planes_before_allocating() {
        let data = fixture();
        for i in 0..data.len() - 1 {
            assert!(layers(&data[..i], &[], 0, 255).is_err());
        }
        let bad = [9, 255, 255, 255, 255];
        assert!(matches!(layers(&bad, &[], 0, 255), Err(Error::Limit)));
        assert!(matches!(
            sample(Cursor::new(bad), 5, 0., 1., 1),
            Err(Error::Limit)
        ));
    }
}
