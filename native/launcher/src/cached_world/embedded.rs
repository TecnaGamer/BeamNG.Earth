//! Extract the offline launcher's read-only PE section in the short-lived
//! installer only. The digest detects corruption, not the signer's identity.
//! No file is handed to the installer until the whole section has passed.
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{self, BufReader, Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
};

const MIB: u64 = 1 << 20;
const MAX_DATA: u64 = 300 * MIB;
const MAX_FILE: u64 = 64 * MIB;

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid embedded mod bundle")
}

pub(super) struct TempBundle(PathBuf);

impl TempBundle {
    fn new(parent: &Path) -> io::Result<Self> {
        fs::create_dir_all(parent)?;
        let mut token = [0; 16];
        getrandom::fill(&mut token)?;
        let dir = parent.join(format!(".bngmod-{:032x}", u128::from_le_bytes(token)));
        #[cfg(unix)]
        std::os::unix::fs::DirBuilderExt::mode(&mut fs::DirBuilder::new(), 0o700).create(&dir)?;
        #[cfg(windows)]
        fs::create_dir(&dir)?;
        Ok(Self(dir))
    }

    pub(super) fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempBundle {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn read<const N: usize>(source: &mut impl Read) -> io::Result<[u8; N]> {
    let mut bytes = [0; N];
    source.read_exact(&mut bytes)?;
    Ok(bytes)
}

// Address section data by PointerToRawData, never by virtual address.
// Validate the declared range before giving the decoder a limited reader.
fn section(exe: &mut File, size: u64) -> io::Result<(u64, u64)> {
    let dos = read::<64>(exe)?;
    if &dos[..2] != b"MZ" {
        return Err(invalid());
    }
    let pe = u64::from(u32::from_le_bytes(dos[60..].try_into().unwrap()));
    exe.seek(SeekFrom::Start(pe))?;
    let coff = read::<24>(exe)?;
    let count = u16::from_le_bytes([coff[6], coff[7]]);
    let optional = u16::from_le_bytes([coff[20], coff[21]]);
    if &coff[..4] != b"PE\0\0" || !(1..=96).contains(&count) || optional < 40 {
        return Err(invalid());
    }
    let header = read::<40>(exe)?;
    let alignment = u64::from(u32::from_le_bytes(header[36..].try_into().unwrap()));
    if header[..2] != [0x0b, 0x02]
        || !alignment.is_power_of_two()
        || !(512..=65536).contains(&alignment)
    {
        return Err(invalid());
    }
    let table = pe + 24 + u64::from(optional);
    let end = table + 40 * u64::from(count);
    exe.seek(SeekFrom::Start(table))?;
    let mut found = None;
    for _ in 0..count {
        let row = read::<40>(exe)?;
        if &row[..8] != b".bngmod\0" {
            continue;
        }
        let len = u64::from(u32::from_le_bytes(row[16..20].try_into().unwrap()));
        let offset = u64::from(u32::from_le_bytes(row[20..24].try_into().unwrap()));
        // IMAGE_SCN_MEM_READ, neither WRITE nor EXECUTE. Allow up to
        // 8 MiB for names, headers and alignment in addition to file data.
        if found.is_some()
            || row[39] & 0xe0 != 0x40
            || offset < end
            || offset + len > size
            || len > MAX_DATA + 8 * MIB
            || !offset.is_multiple_of(alignment)
            || !len.is_multiple_of(alignment)
        {
            return Err(invalid());
        }
        found = Some((offset, len));
    }
    let (offset, len) = found.ok_or_else(invalid)?;
    exe.seek(SeekFrom::Start(offset))?;
    Ok((len, alignment))
}

fn component(value: &str) -> bool {
    if value.is_empty()
        || value.ends_with(['.', ' '])
        || value.contains(['<', '>', ':', '"', '\\', '|', '?', '*'])
        || value.chars().any(char::is_control)
    {
        return false;
    }
    // Win32 also reserves device names with extensions, spaces before
    // the first dot and ISO-8859-1 superscript digits.
    let stem = value
        .split('.')
        .next()
        .unwrap()
        .trim_end_matches(' ')
        .to_ascii_uppercase();
    if matches!(
        stem.as_str(),
        "CON" | "AUX" | "PRN" | "NUL" | "CLOCK$" | "CONIN$" | "CONOUT$"
    ) {
        return false;
    }
    !matches!(
        stem.strip_prefix("COM")
            .or_else(|| stem.strip_prefix("LPT")),
        Some("0" | "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³")
    )
}

fn asset(name: &str) -> bool {
    let Some(("beamng_earth" | "texture_sources", rest)) = name.split_once('/') else {
        return false;
    };
    rest.split('/').all(component)
}

pub(super) fn extract(
    exe: &Path,
    parent: &Path,
    cancelled: impl Fn() -> bool,
) -> io::Result<TempBundle> {
    let check = || {
        if cancelled() {
            Err(io::ErrorKind::Interrupted.into())
        } else {
            Ok::<_, io::Error>(())
        }
    };
    check()?;
    let mut file = File::open(exe)?;
    let meta = file.metadata()?;
    let timestamp = meta.modified()?;
    let (len, alignment) = section(&mut file, meta.len())?;
    let mut source = BufReader::new(file).take(len);
    let magic = read::<8>(&mut source)?;
    if &magic != b"BNGEMOD1" {
        return Err(invalid());
    }
    let mut digest = Sha256::new();
    digest.update(magic);
    let bundle = TempBundle::new(parent)?;
    let mut buf = vec![0; 64 * 1024];
    let mut remaining = MAX_DATA;
    let mut count = 0;
    loop {
        check()?;
        let length = read::<2>(&mut source)?;
        digest.update(length);
        let n = usize::from(u16::from_le_bytes(length));
        if n == 0 {
            break;
        }
        count += 1;
        if n > 4096 || count > 16384 {
            return Err(invalid());
        }
        source.read_exact(&mut buf[..n])?;
        digest.update(&buf[..n]);
        let name = std::str::from_utf8(&buf[..n]).map_err(|_| invalid())?;
        if !asset(name) {
            return Err(invalid());
        }
        let path = bundle.path().join(name);
        let length = read::<8>(&mut source)?;
        digest.update(length);
        let mut bytes = u64::from_le_bytes(length);
        if bytes > MAX_FILE || bytes > remaining || bytes > source.limit() {
            return Err(invalid());
        }
        remaining -= bytes;
        fs::create_dir_all(path.parent().ok_or_else(invalid)?)?;
        let mut out = File::create_new(path)?;
        while bytes > 0 {
            check()?;
            let n = bytes.min(buf.len() as u64) as usize;
            source.read_exact(&mut buf[..n])?;
            digest.update(&buf[..n]);
            out.write_all(&buf[..n])?;
            bytes -= n as u64;
        }
        out.set_modified(timestamp)?;
    }
    let expected = read::<32>(&mut source)?;
    if count == 0 || expected[..] != digest.finalize()[..] || source.limit() >= alignment {
        return Err(invalid());
    }
    let padding = &mut buf[..source.limit() as usize];
    source.read_exact(padding)?;
    if padding.iter().any(|&v| v != 0) {
        return Err(invalid());
    }
    check()?;
    Ok(bundle)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    const TABLE: usize = 64 + 24 + 240;
    const DATA: usize = 512;

    fn image(entries: &[(&str, &[u8])]) -> Vec<u8> {
        let mut pe = vec![0; DATA];
        pe[..2].copy_from_slice(b"MZ");
        pe[60] = 64;
        pe[64..68].copy_from_slice(b"PE\0\0");
        pe[70] = 1;
        pe[84] = 240;
        pe[88..90].copy_from_slice(&[0x0b, 0x02]);
        pe[125] = 2;
        pe[TABLE..TABLE + 8].copy_from_slice(b".bngmod\0");
        pe[TABLE + 21] = 2;
        pe[TABLE + 39] = 0x40;
        pe.extend_from_slice(b"BNGEMOD1");
        for (name, bytes) in entries {
            pe.extend_from_slice(&(name.len() as u16).to_le_bytes());
            pe.extend_from_slice(name.as_bytes());
            pe.extend_from_slice(&(bytes.len() as u64).to_le_bytes());
            pe.extend_from_slice(bytes);
        }
        pe.extend_from_slice(&[0; 2]);
        pe.extend_from_slice(&Sha256::digest(&pe[DATA..]));
        pe.resize(pe.len().next_multiple_of(DATA), 0);
        let bytes = (pe.len() - DATA) as u32;
        pe[TABLE + 16..TABLE + 20].copy_from_slice(&bytes.to_le_bytes());
        pe
    }

    fn fixture() -> (TempBundle, PathBuf, PathBuf) {
        let tmp = TempBundle::new(&std::env::temp_dir()).unwrap();
        let exe = tmp.path().join("test.exe");
        let root = tmp.path().join("temp");
        fs::create_dir(&root).unwrap();
        (tmp, exe, root)
    }

    fn empty(root: &Path) {
        assert_eq!(fs::read_dir(root).unwrap().count(), 0);
    }

    #[test]
    fn streaming_install_preserves_timestamps_and_removes_only_its_own_tree() {
        let (_tmp, exe, root) = fixture();
        let name = "beamng_earth/levels/Québec city/material.json";
        let texture = "texture_sources/art/file.webp";
        let bytes = vec![0x42; 130000];
        fs::write(&exe, image(&[(name, b"{}"), (texture, &bytes)])).unwrap();
        let first = extract(&exe, &root, || false).unwrap();
        let second = extract(&exe, &root, || false).unwrap();
        let path = first.path().join(name);
        assert_eq!(fs::read(&path).unwrap(), b"{}");
        assert_eq!(
            fs::metadata(&path).unwrap().modified().unwrap(),
            fs::metadata(&exe).unwrap().modified().unwrap()
        );
        drop(first);
        assert!(!path.exists());
        assert_eq!(fs::read(second.path().join(texture)).unwrap(), bytes);
        drop(second);
        empty(&root);
    }

    #[test]
    fn reject_ambiguous_or_escaping_names_and_overwrites() {
        for name in [
            "",
            "other/a",
            "beamng_earth",
            "/beamng_earth/a",
            "C:/a",
            "texture_sources/",
        ] {
            assert!(!asset(name));
        }
        for part in [
            ".",
            "..",
            "../b",
            "/b",
            "b//c",
            "a\\b",
            "X:/b",
            "b:ads",
            "b\0c",
            "b.",
            "b ",
            "CON",
            "PRN.txt",
            "conout$",
            "Nul .json",
            "LPT2.txt",
            "com¹",
            "aux",
            "a*",
        ] {
            assert!(!asset(&format!("beamng_earth/{part}")), "{part:?}");
        }
        let (_tmp, exe, root) = fixture();
        let item = ("beamng_earth/a", b"one".as_slice());
        for bad in ["beamng_earth/../../b", "beamng_earth/a", "beamng_earth/a/x"] {
            fs::write(&exe, image(&[item, (bad, b"two")])).unwrap();
            assert!(extract(&exe, &root, || false).is_err());
            empty(&root);
        }
    }

    #[test]
    fn bad_headers_length_digest_padding_or_incomplete_data_leave_no_install() {
        let (_tmp, exe, root) = fixture();
        let name = "beamng_earth/a";
        let bytes = image(&[(name, b"ok")]);
        let length = DATA + 10 + name.len();
        let digest = length + 8 + 2 + 2;
        for (at, value) in [
            (0, 0),
            (64, 0),
            (70, 0),
            (88, 0),
            (125, 0),
            (TABLE, 0),
            (TABLE + 16, 1),
            (TABLE + 21, 0),
            (TABLE + 39, 0xc0),
            (TABLE + 39, 0x60),
            (DATA, 0),
            (DATA + 10, 0xff),
            (length + 3, 5),
            (length + 8, 0),
            (digest, bytes[digest] ^ 1),
            (digest + 32, 1),
        ] {
            let mut bad = bytes.clone();
            bad[at] = value;
            fs::write(&exe, bad).unwrap();
            assert!(extract(&exe, &root, || false).is_err(), "offset {at}");
            empty(&root);
        }
        let mut duplicate = bytes.clone();
        duplicate[70] = 2;
        duplicate.copy_within(TABLE..TABLE + 40, TABLE + 40);
        for bad in [&duplicate[..], &bytes[..digest], &bytes[..10], &image(&[])] {
            fs::write(&exe, bad).unwrap();
            assert!(extract(&exe, &root, || false).is_err());
            empty(&root);
        }
    }

    #[test]
    fn cancellation_in_the_middle_of_a_file_discards_the_tree() {
        let (_tmp, exe, root) = fixture();
        fs::write(&exe, image(&[("beamng_earth/data", &vec![0; 140000])])).unwrap();
        let polls = Cell::new(0);
        let err = extract(&exe, &root, || {
            polls.set(polls.get() + 1);
            polls.get() == 4
        })
        .err()
        .unwrap();
        assert_eq!(err.kind(), io::ErrorKind::Interrupted);
        empty(&root);
    }

    #[test]
    #[ignore = "requires the unsigned offline EXE and its adjacent build manifest"]
    fn verify_packaged_assets() {
        let exe =
            PathBuf::from(std::env::var_os("BEAMNG_PREVIEW_EXE").expect("BEAMNG_PREVIEW_EXE"));
        let manifest: serde_json::Value =
            serde_json::from_slice(&fs::read(exe.with_extension("exe.json")).unwrap()).unwrap();
        let (_tmp, _, root) = fixture();
        let staged = extract(&exe, &root, || false).unwrap();
        let mut expected = manifest["files"].as_object().unwrap().clone();
        let mut dirs = vec![staged.path().to_owned()];
        while let Some(dir) = dirs.pop() {
            for item in fs::read_dir(dir).unwrap() {
                let path = item.unwrap().path();
                if path.is_dir() {
                    dirs.push(path);
                    continue;
                }
                let name = path
                    .strip_prefix(staged.path())
                    .unwrap()
                    .to_str()
                    .unwrap()
                    .replace(std::path::MAIN_SEPARATOR, "/");
                let sha = format!("{:x}", Sha256::digest(fs::read(&path).unwrap()));
                assert_eq!(expected.remove(&name).unwrap(), sha, "{name}");
            }
        }
        assert!(expected.is_empty());
        drop(staged);
        empty(&root);
    }

    #[test]
    #[ignore = "requires the release-mode EXE and space for a full mod installation"]
    fn install_packaged_assets_twice() {
        let exe =
            PathBuf::from(std::env::var_os("BEAMNG_PREVIEW_EXE").expect("BEAMNG_PREVIEW_EXE"));
        let (tmp, _, root) = fixture();
        let user = tmp.path();
        let vars = std::collections::HashMap::from([("BNE_CLIFFS".to_owned(), "on".to_owned())]);
        for phase in ["installed", "current"] {
            let start = std::time::Instant::now();
            let staged = extract(&exe, &root, || false).unwrap();
            let extracted = start.elapsed();
            let status =
                earth_texdds::install_mod(staged.path(), user, false, &vars, Default::default())
                    .unwrap();
            drop(staged);
            let elapsed = start.elapsed();
            println!("{phase} extracted={extracted:?} overall={elapsed:?} {status:?}");
            assert_eq!(status.status, phase);
            let dest = user.join("mods/unpacked/beamng_earth");
            let stamp: serde_json::Value =
                serde_json::from_slice(&fs::read(dest.join(".bne_textures.json")).unwrap())
                    .unwrap();
            assert_eq!(stamp.as_object().unwrap().len(), 277);
            for (key, row) in stamp.as_object().unwrap() {
                let data = fs::read(dest.join(key)).unwrap();
                assert_eq!(row["size"], data.len());
                assert_eq!(row["sha256"], format!("{:x}", Sha256::digest(data)));
            }
            empty(&root);
        }
    }
}
