//! Read the v1 EGM2008 tables written by gravity._save_derived. Keep three
//! handles and one row buffer instead of retaining the coefficient triangles.
//! The data is read in order during synthesis and rewound for the next point.
use super::model::{Row, Tables, EGM2008_A, EGM2008_GM, EGM2008_HEIGHT_OFFSET, EGM2008_NMAX};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{self, Read, Seek, SeekFrom},
    path::Path,
};

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid EGM2008 cache")
}

fn regular(path: &Path) -> io::Result<File> {
    if !fs::symlink_metadata(path)?.is_file() {
        return Err(invalid());
    }
    File::open(path)
}

pub(super) struct Npy {
    file: File,
    base: u64,
    position: usize,
    len: usize,
}

impl Npy {
    /// Only little-endian, C-order NumPy v1 arrays produced by np.save.
    /// The caller supplies the shape. Zero columns denotes a vector.
    pub(super) fn open(path: &Path, dtype: &str, rows: usize, cols: usize) -> io::Result<Self> {
        Self::open_shape(path, dtype, rows, &[cols]).map(|(array, _)| array)
    }

    fn open_shape(
        path: &Path,
        dtype: &str,
        rows: usize,
        columns: &[usize],
    ) -> io::Result<(Self, usize)> {
        let width = match dtype {
            "<f4" => 4,
            "<f8" | "<i8" => 8,
            _ => return Err(invalid()),
        };
        let mut file = regular(path)?;
        let mut prefix = [0; 10];
        file.read_exact(&mut prefix)?;
        let size = u16::from_le_bytes([prefix[8], prefix[9]]) as usize;
        if &prefix[..8] != b"\x93NUMPY\x01\0" || size > 512 {
            return Err(invalid());
        }
        let mut header = [0; 512];
        file.read_exact(&mut header[..size])?;
        let text = std::str::from_utf8(&header[..size]).map_err(|_| invalid())?;
        let text = text
            .strip_suffix('\n')
            .ok_or_else(invalid)?
            .trim_end_matches(' ');
        let cols = columns
            .iter()
            .copied()
            .find(|&cols| {
                let shape = if cols == 0 {
                    format!("({rows},)")
                } else {
                    format!("({rows}, {cols})")
                };
                text == format!(
                    "{{'descr': '{dtype}', 'fortran_order': False, 'shape': {shape}, }}"
                )
            })
            .ok_or_else(invalid)?;
        let len = rows
            .checked_mul(cols.max(1))
            .and_then(|n| n.checked_mul(width))
            .ok_or_else(invalid)?;
        let base = (10 + size) as u64;
        if base.checked_add(len as u64) != Some(file.metadata()?.len()) {
            return Err(invalid());
        }
        Ok((
            Self {
                file,
                base,
                position: 0,
                len,
            },
            cols,
        ))
    }

    /// Byte offsets are relative to the first array element.
    pub(super) fn read(&mut self, offset: usize, dst: &mut [u8]) -> io::Result<()> {
        let end = offset
            .checked_add(dst.len())
            .filter(|&n| n <= self.len)
            .ok_or_else(invalid)?;
        if self.position != offset {
            self.file.seek(SeekFrom::Start(self.base + offset as u64))?;
        }
        self.position = usize::MAX;
        self.file.read_exact(dst)?;
        self.position = end;
        Ok(())
    }

    pub(super) fn read_f64(
        &mut self,
        start: usize,
        dst: &mut [f64],
        buf: &mut Vec<u8>,
    ) -> io::Result<()> {
        let bytes = std::mem::size_of_val(dst);
        if buf.len() < bytes {
            buf.resize(bytes, 0);
        }
        self.read(start.checked_mul(8).ok_or_else(invalid)?, &mut buf[..bytes])?;
        let mut bad = false;
        for (value, &bytes) in dst.iter_mut().zip(buf.as_chunks::<8>().0.iter()) {
            *value = f64::from_le_bytes(bytes);
            bad |= !value.is_finite();
        }
        if bad {
            return Err(invalid());
        }
        Ok(())
    }
}

// The writer emits one flat JSON object with seven scalar fields. Accept
// only that subset, with no nested values, duplicate keys or escapes.
fn metadata(path: &Path) -> io::Result<(usize, usize, &'static str)> {
    let mut text = String::new();
    regular(path)?.take(1025).read_to_string(&mut text)?;
    if text.len() > 1024 {
        return Err(invalid());
    }
    let body = text
        .trim()
        .strip_prefix('{')
        .and_then(|s| s.strip_suffix('}'))
        .ok_or_else(invalid)?;
    let mut fields = BTreeMap::new();
    for pair in body.split(',') {
        let (key, value) = pair.split_once(':').ok_or_else(invalid)?;
        if fields.insert(key.trim(), value.trim()).is_some() {
            return Err(invalid());
        }
    }
    let field = |key| fields.get(key).copied().ok_or_else(invalid);
    let name = field("\"name\"")?
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .ok_or_else(invalid)?;
    if fields.len() != 7
        || name.contains(['"', '\\'])
        || name.chars().any(char::is_control)
        || field("\"gm\"")?.parse() != Ok(EGM2008_GM)
        || field("\"a\"")?.parse() != Ok(EGM2008_A)
        || field("\"height_offset\"")?.parse() != Ok(EGM2008_HEIGHT_OFFSET)
    {
        return Err(invalid());
    }
    let nmax = field("\"nmax\"")?.parse().map_err(|_| invalid())?;
    let every = field("\"check_every\"")?.parse().map_err(|_| invalid())?;
    // The writer takes floor(100 / log10(growth)) with growth >= 2.
    if !(1..=EGM2008_NMAX).contains(&nmax) || !(1..=332).contains(&every) {
        return Err(invalid());
    }
    let dtype = match field("\"dtype\"")? {
        "\"float32\"" => "<f4",
        "\"float64\"" => "<f8",
        _ => return Err(invalid()),
    };
    Ok((nmax, every, dtype))
}

pub struct Derived {
    nmax: usize,
    every: usize,
    zonal: Vec<f64>,
    log_sect: Vec<f64>,
    sect_next: Vec<f64>,
    ra: Npy,
    rb: Npy,
    coef: Npy,
    width: usize,
    cols: usize,
    buf: Vec<u8>,
}

impl Derived {
    /// Open a derived model directory, e.g. egm2008_model_v1_2190_float32.
    /// Missing or damaged tables return an error so the caller can fall back.
    pub fn open(dir: &Path) -> io::Result<Self> {
        if !fs::symlink_metadata(dir)?.is_dir() {
            return Err(invalid());
        }
        let (nmax, every, dtype) = metadata(&dir.join("meta.json"))?;
        let len = (nmax + 1) * (nmax + 2) / 2;
        let (coef, cols) = Npy::open_shape(&dir.join("coef.npy"), dtype, len, &[10, 8])?;
        let width = if dtype == "<f4" { 4 } else { 8 };
        let mut buf = vec![0; (nmax + 2) * 8];
        // Verify the persisted offsets once. Subsequent rows use the formula.
        Npy::open(&dir.join("off.npy"), "<i8", nmax + 2, 0)?.read(0, &mut buf)?;
        for (n, bytes) in buf.as_chunks::<8>().0.iter().enumerate() {
            if u64::from_le_bytes(*bytes) != (n * (n + 1) / 2) as u64 {
                return Err(invalid());
            }
        }
        let mut vector = |name: &str, count| {
            let mut values = vec![0.; count];
            Npy::open(&dir.join(name), "<f8", count, 0)?.read_f64(0, &mut values, &mut buf)?;
            Ok::<_, io::Error>(values)
        };
        Ok(Self {
            nmax,
            every,
            coef,
            width,
            cols,
            ra: Npy::open(&dir.join("ra.npy"), "<f8", len, 0)?,
            rb: Npy::open(&dir.join("rb.npy"), "<f8", len, 0)?,
            zonal: vector("zonal.npy", 21)?,
            log_sect: vector("log_sect.npy", nmax + 1)?,
            sect_next: vector("sect_next.npy", nmax + 1)?,
            buf: vec![0; (nmax + 1) * cols * width],
        })
    }
}

impl Tables for Derived {
    fn nmax(&self) -> usize {
        self.nmax
    }
    fn check_every(&self) -> usize {
        self.every
    }
    fn zonal(&self) -> &[f64] {
        &self.zonal
    }
    fn log_sect(&self) -> &[f64] {
        &self.log_sect
    }
    fn sect_next(&self) -> &[f64] {
        &self.sect_next
    }

    fn row(&mut self, n: usize, scratch: &mut Row) -> io::Result<()> {
        if n > self.nmax
            || scratch.ra.len() <= n
            || scratch.rb.len() <= n
            || scratch.coef.len() <= n
        {
            return Err(invalid());
        }
        let start = n * (n + 1) / 2;
        self.ra
            .read_f64(start, &mut scratch.ra[..=n], &mut self.buf)?;
        self.rb
            .read_f64(start, &mut scratch.rb[..=n], &mut self.buf)?;
        let stride = self.width * self.cols;
        let buf = &mut self.buf[..(n + 1) * stride];
        self.coef.read(start * stride, buf)?;
        // EGM2008's default precision and correction layout. Decode a complete
        // fixed-size record so the compiler can widen adjacent values together.
        if stride == 40 {
            let mut bad = false;
            for (dst, bytes) in scratch.coef.iter_mut().zip(buf.as_chunks::<40>().0) {
                for (v, &src) in dst.iter_mut().zip(bytes.as_chunks::<4>().0) {
                    let x = f32::from_le_bytes(src);
                    bad |= !x.is_finite();
                    *v = f64::from(x);
                }
            }
            return if bad { Err(invalid()) } else { Ok(()) };
        }
        for (row, bytes) in scratch.coef.iter_mut().zip(buf.chunks_exact(stride)) {
            if self.width == 4 {
                for (dst, &src) in row.iter_mut().zip(bytes.as_chunks::<4>().0) {
                    *dst = f32::from_le_bytes(src) as f64;
                }
            } else {
                for (dst, &src) in row.iter_mut().zip(bytes.as_chunks::<8>().0) {
                    *dst = f64::from_le_bytes(src);
                }
            }
            row[self.cols..].fill(0.);
            if !row.iter().all(|v| v.is_finite()) {
                return Err(invalid());
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    const META: &str = r#"{"nmax": 1, "gm": 398600441500000.0, "a": 6378136.3, "name": "EGM2008/1", "height_offset": -0.41, "check_every": 286, "dtype": "float32"}"#;

    fn array(path: &Path, dtype: &str, shape: &str, data: &[u8]) {
        let dict = format!("{{'descr': '{dtype}', 'fortran_order': False, 'shape': {shape}, }}");
        let mut bytes = b"\x93NUMPY\x01\0\x76\0".to_vec();
        bytes.extend(format!("{dict:117}\n").as_bytes());
        bytes.extend(data);
        fs::write(path, bytes).unwrap();
    }

    struct Fixture(PathBuf);

    impl Fixture {
        fn new(case: &str) -> Self {
            let dir = std::env::temp_dir().join(format!("earth-egm-{}-{case}", std::process::id()));
            fs::create_dir(&dir).unwrap();
            fs::write(dir.join("meta.json"), META).unwrap();
            for (name, count) in [
                ("ra", 3),
                ("rb", 3),
                ("sect_next", 2),
                ("log_sect", 2),
                ("zonal", 21),
            ] {
                let data: Vec<_> = (0..count).flat_map(|i| (i as f64).to_le_bytes()).collect();
                array(
                    &dir.join(format!("{name}.npy")),
                    "<f8",
                    &format!("({count},)"),
                    &data,
                );
            }
            let offsets: Vec<_> = [0i64, 1, 3]
                .into_iter()
                .flat_map(i64::to_le_bytes)
                .collect();
            array(&dir.join("off.npy"), "<i8", "(3,)", &offsets);
            let coef: Vec<_> = (0..30).flat_map(|i| (i as f32).to_le_bytes()).collect();
            array(&dir.join("coef.npy"), "<f4", "(3, 10)", &coef);
            Self(dir)
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    fn scratch() -> Row {
        Row {
            ra: vec![0.; 2],
            rb: vec![0.; 2],
            coef: vec![[1.; 10]; 2],
        }
    }

    #[test]
    fn rows_rewind_and_expand_both_precisions() {
        let Fixture(ref dir) = Fixture::new("rewind");
        let mut row = scratch();
        {
            let mut model = Derived::open(dir).unwrap();
            assert_eq!(model.nmax(), 1);
            assert_eq!(model.check_every(), 286);
            assert_eq!(model.zonal()[20], 20.);
            model.row(1, &mut row).unwrap();
            assert_eq!(row.ra, [1., 2.]);
            assert_eq!(row.coef[1][9], 29.);
            model.row(0, &mut row).unwrap();
            assert_eq!(row.rb[0], 0.);
            assert_eq!(row.coef[0][0], 0.);
            assert!(model.row(usize::MAX, &mut row).is_err());
        }
        fs::write(dir.join("meta.json"), META.replace("float32", "float64")).unwrap();
        let data: Vec<_> = (0..24)
            .flat_map(|i| (i as f64 + f64::EPSILON).to_le_bytes())
            .collect();
        array(&dir.join("coef.npy"), "<f8", "(3, 8)", &data);
        let mut model = Derived::open(dir).unwrap();
        model.row(0, &mut row).unwrap();
        assert_eq!(row.coef[0][1], 1. + f64::EPSILON);
        assert_eq!(&row.coef[0][8..], &[0., 0.]);
    }

    #[test]
    fn rejects_bad_metadata_and_shapes_before_synthesis() {
        let Fixture(ref dir) = Fixture::new("corrupt");
        for bad in [
            META.replace("286", "0"),
            META.replace("\"nmax\": 1", "\"nmax\": 2191"),
            META.replace("float32", "float64"),
            META.replace("6378136.3", "0"),
            " ".repeat(1025),
        ] {
            fs::write(dir.join("meta.json"), bad).unwrap();
            assert!(Derived::open(dir).is_err());
        }
        fs::write(dir.join("meta.json"), META).unwrap();
        for (dtype, shape, size) in [
            ("<f4", "(3, 10)", 119),
            ("<f4", "(10, 3)", 120),
            ("|O", "(3, 10)", 120),
        ] {
            array(&dir.join("coef.npy"), dtype, shape, &vec![0; size]);
            assert!(Derived::open(dir).is_err());
        }
    }

    #[test]
    fn rejects_nonfinite_row_and_invalid_offset_table() {
        let Fixture(ref dir) = Fixture::new("offset");
        let mut values = [0; 120];
        values[116..].copy_from_slice(&f32::NAN.to_le_bytes());
        array(&dir.join("coef.npy"), "<f4", "(3, 10)", &values);
        let mut model = Derived::open(dir).unwrap();
        assert!(model.row(1, &mut scratch()).is_err());
        array(&dir.join("off.npy"), "<i8", "(3,)", &[0; 24]);
        assert!(Derived::open(dir).is_err());
    }
}
