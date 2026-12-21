//! Stream sorted installer records using the existing indent=0, ensure_ascii
//! format. Publish only after all bytes have reached the file.
use std::{
    fs::{self, OpenOptions},
    io::{self, BufWriter, Write},
    path::Path,
    sync::atomic::{AtomicU64, Ordering},
};

pub struct Entry {
    pub name: String,
    pub key: String,
    pub size: u64,
    pub digest: String,
}

fn quoted(out: &mut impl Write, text: &str) -> io::Result<()> {
    out.write_all(b"\"")?;
    let mut start = 0;
    for (i, c) in text.char_indices() {
        if (' '..='~').contains(&c) && c != '"' && c != '\\' {
            continue;
        }
        out.write_all(&text.as_bytes()[start..i])?;
        match c {
            '"' | '\\' => out.write_all(&[b'\\', c as u8])?,
            '\n' => out.write_all(b"\\n")?,
            '\t' => out.write_all(b"\\t")?,
            '\r' => out.write_all(b"\\r")?,
            '\x08' => out.write_all(b"\\b")?,
            '\x0c' => out.write_all(b"\\f")?,
            _ => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    write!(out, "\\u{unit:04x}")?;
                }
            }
        }
        start = i + c.len_utf8();
    }
    out.write_all(&text.as_bytes()[start..])?;
    out.write_all(b"\"")
}

fn encode(out: &mut impl Write, items: &[Entry], nl: &str) -> io::Result<()> {
    out.write_all(b"{")?;
    for (i, item) in items.iter().enumerate() {
        if i != 0 {
            out.write_all(b",")?;
        }
        out.write_all(nl.as_bytes())?;
        quoted(out, &item.name)?;
        write!(out, ": {{{nl}\"key\": ")?;
        quoted(out, &item.key)?;
        write!(out, ",{nl}\"sha256\": ")?;
        quoted(out, &item.digest)?;
        write!(out, ",{nl}\"size\": {}{nl}}}", item.size)?;
    }
    if !items.is_empty() {
        out.write_all(nl.as_bytes())?;
    }
    out.write_all(b"}")
}

pub fn publish(dest: &Path, mut items: Vec<Entry>) -> io::Result<()> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    items.sort_unstable_by(|a, b| a.name.cmp(&b.name));
    let nl = if cfg!(windows) { "\r\n" } else { "\n" };
    for _ in 0..64 {
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        let tmp = dest.with_file_name(format!(".bnge-stamp-{}-{id}.tmp", std::process::id()));
        let file = match OpenOptions::new().create_new(true).write(true).open(&tmp) {
            Ok(f) => f,
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        };
        let result = (|| {
            let mut out = BufWriter::with_capacity(32 * 1024, file);
            encode(&mut out, &items, nl)?;
            out.flush()?;
            drop(out);
            fs::rename(&tmp, dest)
        })();
        if result.is_err() {
            let _ = fs::remove_file(&tmp);
        }
        return result;
    }
    Err(io::Error::new(
        io::ErrorKind::AlreadyExists,
        "no free texture stamp temporary file",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ascii_and_utf16_escapes() {
        let mut out = vec![];
        quoted(&mut out, "é\t\x7f🍃\n\\\"").unwrap();
        assert_eq!(out, br#""\u00e9\t\u007f\ud83c\udf43\n\\\"""#);
    }
    #[test]
    fn preserves_windows_newlines_and_empty_stamp() {
        let mut out = vec![];
        encode(&mut out, &[], "\r\n").unwrap();
        assert_eq!(out, b"{}");
        out.clear();
        encode(
            &mut out,
            &[Entry {
                name: "x".into(),
                key: "a".into(),
                size: 4,
                digest: "b".into(),
            }],
            "\r\n",
        )
        .unwrap();
        assert_eq!(
            out,
            b"{\r\n\"x\": {\r\n\"key\": \"a\",\r\n\"sha256\": \"b\",\r\n\"size\": 4\r\n}\r\n}"
        );
    }
    #[test]
    fn failed_publish_leaves_no_temp_files() {
        let root = std::env::temp_dir().join(format!("earth-stamp-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let dest = root.join("stamp");
        fs::create_dir(&dest).unwrap();
        assert!(publish(&dest, vec![]).is_err());
        assert_eq!(fs::read_dir(&root).unwrap().count(), 1);
        fs::remove_dir(dest).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
