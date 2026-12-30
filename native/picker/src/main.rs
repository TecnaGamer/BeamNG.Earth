//! One STA per request. The parent owns the deadline and can terminate even
//! a stuck third-party Explorer extension without taking down the server.
#[cfg(windows)]
mod dialog;

use std::io::{self, Write};
use std::process::ExitCode;

#[derive(Debug, PartialEq)]
struct Request {
    folder: bool,
    title: String,
    start: String,
    filter: String,
}

impl Request {
    fn read(get: impl Fn(&str) -> Option<String>) -> Option<Self> {
        let folder = match get("BNGE_PICK_KIND")?.as_str() {
            "file" => false,
            "folder" => true,
            _ => return None,
        };
        Some(Self {
            folder,
            title: get("BNGE_PICK_TITLE").unwrap_or_default(),
            start: get("BNGE_PICK_START").unwrap_or_default(),
            filter: get("BNGE_PICK_FILTER")?,
        })
    }

    fn filters(&self) -> Option<Vec<(&str, &str)>> {
        let mut fields = self.filter.split('|');
        let mut pairs = Vec::new();
        while let Some(label) = fields.next() {
            let spec = fields.next()?;
            if label.is_empty() || spec.is_empty() {
                return None;
            }
            pairs.push((label, spec));
        }
        Some(pairs)
    }
}

// The launcher consumes a single UTF-8 path without a BOM or newline.
// Only a genuine cancellation should suppress the manual entry prompt.
fn finish(path: Result<Option<String>, ()>, mut out: impl Write) -> u8 {
    match path {
        Ok(Some(path)) if !path.is_empty() => {
            if out
                .write_all(path.as_bytes())
                .and_then(|_| out.flush())
                .is_ok()
            {
                return 0;
            }
            2
        }
        Ok(None) => 1,
        _ => 2,
    }
}

fn main() -> ExitCode {
    let path = Request::read(|k| std::env::var(k).ok())
        .ok_or(())
        .and_then(|req| {
            let filters = req.filters().ok_or(())?;
            #[cfg(windows)]
            return dialog::show(&req, &filters);
            #[cfg(not(windows))]
            {
                let _ = filters;
                Err(())
            }
        });
    finish(path, io::stdout().lock()).into()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_request_and_literal_filters() {
        let r = Request::read(|k| {
            Some(
                match k {
                    "BNGE_PICK_KIND" => "file",
                    "BNGE_PICK_TITLE" => "$title 道路",
                    "BNGE_PICK_FILTER" => "Game.exe|Game.exe|Programs (*.exe)|*.exe|All files|*.*",
                    _ => return None,
                }
                .to_string(),
            )
        })
        .unwrap();
        assert!(!r.folder);
        assert_eq!(r.title, "$title 道路");
        assert_eq!(r.start, "");
        assert_eq!(
            r.filters().unwrap(),
            [
                ("Game.exe", "Game.exe"),
                ("Programs (*.exe)", "*.exe"),
                ("All files", "*.*")
            ]
        );
    }

    #[test]
    fn malformed_requests_never_open_a_window() {
        assert!(Request::read(|_| None).is_none());
        assert!(Request::read(|_| Some("other".into())).is_none());
        let mut r = Request::read(|k| {
            Some(
                if k == "BNGE_PICK_KIND" {
                    "folder"
                } else {
                    "All files|*.*"
                }
                .into(),
            )
        })
        .unwrap();
        assert!(r.folder);
        assert_eq!(r.filters().unwrap(), [("All files", "*.*")]);
        for s in ["", "a|b|c", "a|", "|b"] {
            r.filter = s.into();
            assert_eq!(r.filters(), None);
        }
    }

    #[test]
    fn path_cancel_and_error_channels() {
        let mut out = Vec::new();
        assert_eq!(finish(Ok(None), &mut out), 1);
        assert_eq!(finish(Err(()), &mut out), 2);
        assert_eq!(finish(Ok(Some(String::new())), &mut out), 2);
        assert!(out.is_empty());
        let path = r"C:\Games\道路\café.exe";
        assert_eq!(finish(Ok(Some(path.into())), &mut out), 0);
        assert_eq!(out, path.as_bytes());
        assert_eq!(finish(Ok(Some(path.into())), &mut [0u8; 1][..]), 2);
    }
}
