//! Format rules shared by registry discovery, installation and saved records.
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;

pub fn safe_file(name: &str) -> bool {
    let Some(base) = name.strip_suffix(".py") else {
        return false;
    };
    let b = base.as_bytes();
    (1..=121).contains(&b.len())
        && b[0].is_ascii_alphanumeric()
        && b[1..]
            .iter()
            .all(|c| c.is_ascii_alphanumeric() || b"._ -".contains(c))
}

const WINDOW: u64 = 16_384;

pub fn log_window(path: &Path) -> io::Result<Vec<u8>> {
    let mut file = File::open(path)?;
    let end = file.seek(SeekFrom::End(0))?;
    file.seek(SeekFrom::Start(end.saturating_sub(WINDOW)))?;
    let mut bytes = Vec::with_capacity(end.min(WINDOW) as usize);
    file.take(WINDOW).read_to_end(&mut bytes)?;     // (a companion may be writing it now)
    Ok(bytes)
}

pub fn lines(text: &str) -> impl DoubleEndedIterator<Item = &str> {
    // str.strip also treats these four ASCII information separators as whitespace.
    text.split(['\r', '\n']).filter(|line| {
        line.chars()
            .any(|c| !(c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn admission() {
        for s in ["a.py", "8- 1.._X.py", "B .py"] {
            assert!(safe_file(s));
        }
        for s in [
            "", ".py", ".a.py", "_x.py", "π.py", "f.PY", "f.py\n", "a/b.py", "x\\y.py", "a\0b.py",
        ] {
            assert!(!safe_file(s));
        }
        assert!(safe_file(&format!("{}.py", "a".repeat(121))));
        assert!(!safe_file(&format!("{}.py", "a".repeat(122))));
    }

    #[test]
    fn nonblank_preserves_padding() {
        assert_eq!(
            lines("  a  \r\n\t\r\u{1c}\u{1f}\n\u{2007}\rx\u{2028}y\n").collect::<Vec<_>>(),
            ["  a  ", "x\u{2028}y"]
        );
    }

    #[test]
    fn tail_is_in_bytes() {
        let path = std::env::temp_dir().join(format!("addon-store-{}.log", std::process::id()));
        let mut f = File::create_new(&path).unwrap();
        use std::io::Write;
        f.write_all("π".as_bytes()).unwrap();
        f.write_all(&vec![b'\n'; WINDOW as usize - 1]).unwrap();
        drop(f);
        let result = log_window(&path);
        std::fs::remove_file(path).unwrap();
        let bytes = result.unwrap();
        assert_eq!(bytes.len(), WINDOW as usize);
        assert_eq!(bytes[0], 0x80);
    }
}
