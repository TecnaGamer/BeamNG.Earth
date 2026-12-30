//! Positive grammar for the mapdata mirror. Names are never opened or joined here.
use std::borrow::Cow;

pub struct Grammar {
    pub layers: Vec<String>,
    pub marker: String,
    pub pack: String,
    pub road: String,
    pub pack_mark: String,
}

/// The fields of mapdata.G, borrowed from the parent and the writer's vocabulary.
pub type Node<'a> = (
    &'a str,
    Option<&'a str>,
    usize,
    Option<&'a str>,
    Option<&'a str>,
);
pub const ROOT: Node = ("ROOT", None, 0, None, None);

pub fn foreign(depth: usize) -> Node<'static> {
    ("FOREIGN", None, depth, None, None)
}

pub fn canon(name: &str, nt: bool) -> Option<Cow<'_, str>> {
    if !(1..=255).contains(&name.len())
        || matches!(name, "." | "..")
        || !name
            .bytes()
            .all(|b| (0x21..=0x7e).contains(&b) && !matches!(b, b'/' | b'\\'))
    {
        return None;
    }
    if !nt {
        return Some(Cow::Borrowed(name));
    }
    if name.ends_with('.') || name.contains([':', '<', '>', '"', '|', '?', '*', '~']) {
        return None;
    }
    let name = if name.bytes().any(|b| b.is_ascii_uppercase()) {
        Cow::Owned(name.to_ascii_lowercase())
    } else {
        Cow::Borrowed(name)
    };
    let stem = name.split('.').next()?;
    if matches!(stem, "con" | "prn" | "aux" | "nul" | "conin$" | "conout$")
        || matches!(
            stem.as_bytes(),
            [b'c', b'o', b'm', b'1'..=b'9'] | [b'l', b'p', b't', b'1'..=b'9']
        )
    {
        return None;
    }
    Some(name)
}

fn digits(s: &str, limit: usize) -> bool {
    (1..=limit).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit())
}

fn positive(s: &str, limit: usize) -> bool {
    !s.starts_with('0') && digits(s, limit)
}

fn tile(s: &str, limit: usize) -> bool {
    s == "0" || positive(s, limit)
}

// Called after canon() has checked the ASCII alphabet.
fn release(src: &str, name: &str) -> bool {
    match src {
        "overture" | "overture-pmt" => {
            // Same shape as overture.RELEASE_RE. Day 31 is accepted in any month.
            let Some((date, revision)) = name.split_once('.') else {
                return false;
            };
            let [b'2', b'0', b'2'..=b'9', b'0'..=b'9', b'-', m1, m2, b'-', d1, d2] =
                date.as_bytes()
            else {
                return false;
            };
            matches!((m1, m2), (b'0', b'1'..=b'9') | (b'1', b'0'..=b'2'))
                && matches!(
                    (d1, d2),
                    (b'0', b'1'..=b'9') | (b'1'..=b'2', b'0'..=b'9') | (b'3', b'0'..=b'1')
                )
                && digits(revision, 2)
        }
        "chm" | "worldcover" => {
            let Some((version, rest)) = name.strip_prefix('v').and_then(|s| s.split_once('-'))
            else {
                return false;
            };
            if !digits(version, 4) {
                return false;
            }
            if src == "worldcover" {
                return rest.len() == 4 && digits(rest, 4);
            }
            let (model, bc) = rest
                .split_once("-bc")
                .map_or((rest, None), |(m, b)| (m, Some(b)));
            if !(1..=16).contains(&model.len())
                || !model
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
            {
                return false;
            }
            if let Some(mut s) = bc {
                for _ in 0..2 {
                    if let Some(tail) = s.strip_prefix('x') {
                        s = tail;
                    } else if s.len() >= 10
                        && s[..10]
                            .bytes()
                            .all(|b| matches!(b,b'0'..=b'9' | b'a'..=b'f'))
                    {
                        s = &s[10..];
                    } else {
                        return false;
                    }
                }
                s.is_empty()
            } else {
                true
            }
        }
        _ => false,
    }
}

fn leaf(name: &str, roads: bool) -> Option<(&'static str, &'static str)> {
    let mut parts = name.split('.').peekable();
    if !tile(parts.next()?, 10) {
        return None;
    }
    let kind = match parts.peek() {
        Some(&"dec") if roads => {
            parts.next();
            "DEC"
        }
        Some(&"lanes") if roads => {
            parts.next();
            "LANES"
        }
        _ => "MIRROR",
    };
    let Some(pid) = parts.next() else {
        return Some(("ENTRY", kind));
    };
    if !positive(pid, 10) || !digits(parts.next()?, 20) {
        return None;
    }
    // Only the older temporary writer can omit its sequence number.
    let tag = match parts.next()? {
        "tmp" => "TMP",
        n if digits(n, 20) => match parts.next()? {
            "tmp" => "TMP",
            "old" => "ASIDE",
            _ => return None,
        },
        _ => return None,
    };
    parts.next().is_none().then_some((tag, kind))
}

pub fn npy(name: &str) -> bool {
    let Some(stem) = name.strip_suffix(".npy") else {
        return false;
    };
    (1..=128).contains(&stem.len())
        && !stem.starts_with(['.', '-'])
        && stem
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-'))
}

impl Grammar {
    fn layer(&self, src: &str, name: &str) -> Option<&str> {
        let base = match name.split_once('.') {
            Some((base, v)) if positive(v, 4) => base,
            Some(_) => return None,
            None => name,
        };
        if !(1..=32).contains(&base.len())
            || !base.as_bytes()[0].is_ascii_lowercase()
            || !base.bytes().all(|b| b.is_ascii_lowercase() || b == b'_')
        {
            return None;
        }
        match src {
            "worldcover" if base == "landcover" => Some("landcover"),
            "chm" if base == "canopy" => Some("canopy"),
            "overture" | "overture-pmt" => self
                .layers
                .iter()
                .find(|s| s.as_str() == base)
                .map(String::as_str),
            _ => None,
        }
    }

    pub fn member(&self, kind: &str, name: &str) -> bool {
        name == self.marker
            || match kind {
                "MIRROR" => name == self.pack || npy(name),
                "DEC" => name == self.road,
                _ => false,
            }
    }

    pub fn child<'a>(&'a self, parent: Node<'a>, name: &str, dir: bool, nt: bool) -> Node<'a> {
        let (tag, kind, depth, mut src, mut base) = parent;
        let depth = depth.saturating_add(1);
        let no = foreign(depth);
        if !matches!(tag, "ROOT" | "PREFIX" | "ENTRY" | "ASIDE") {
            return no;
        }
        let Some(c) = canon(name, nt) else { return no };
        let c = c.as_ref();
        if matches!(tag, "ENTRY" | "ASIDE") {
            return if !dir && kind.is_some_and(|k| self.member(k, c)) {
                ("MEMBER", kind, depth, src, base)
            } else {
                no
            };
        }
        if !dir {
            return if depth == 1 && c == ".grew" {
                ("SIGNAL", None, depth, None, None)
            } else {
                no
            };
        }
        match depth {
            1 if c.strip_prefix('v').is_some_and(|v| positive(v, 4)) => {}
            2 => {
                src = Some(match c {
                    "overture" => "overture",
                    "worldcover" => "worldcover",
                    "chm" => "chm",
                    _ if c
                        .strip_prefix("overture-pmt")
                        .is_some_and(|v| positive(v, 4)) =>
                    {
                        "overture-pmt"
                    }
                    _ => return no,
                })
            }
            3 if src.is_some_and(|s| release(s, c)) => {}
            4 => {
                base = src.and_then(|s| self.layer(s, c));
                if base.is_none() {
                    return no;
                }
            }
            5 if tile(c, 2) => {}
            6 if tile(c, 10) => {}
            7 => {
                return leaf(c, base == Some("roads"))
                    .map_or(no, |(t, k)| (t, Some(k), depth, src, base))
            }
            _ => return no,
        }
        ("PREFIX", None, depth, src, base)
    }

    /// Look up canonical keys only, never paths. False means an unreadable marker.
    pub fn payload<E>(
        &self,
        kind: &str,
        has_marker: bool,
        head: Option<&[u8]>,
        nt: bool,
        mut lookup: impl FnMut(&str) -> Result<(), E>,
    ) -> Result<bool, E> {
        if !has_marker {
            return Ok(true);
        }
        if kind == "DEC" {
            lookup(&self.road)?;
        }
        if kind != "MIRROR" {
            return Ok(true);
        }
        let Some(mut head) = head else {
            return Ok(false);
        };
        lookup(&self.pack)?;
        // Walk bytes.splitlines() in place (CR, LF, CRLF), avoiding a second
        // copy of large legacy array lists and unbounded scratch strings.
        let mut line = 0;
        let mut key = String::new();
        while !head.is_empty() {
            let end = head
                .iter()
                .position(|&b| matches!(b, b'\r' | b'\n'))
                .unwrap_or(head.len());
            let item = &head[..end];
            head = match &head[end..] {
                [b'\r', b'\n', tail @ ..] | [_, tail @ ..] => tail,
                [] => &[],
            };
            line += 1;
            if line == 2 && item == self.pack_mark.as_bytes() {
                break;
            }
            if line > 1 && (1..=128).contains(&item.len()) && item.is_ascii() {
                key.clear();
                key.push_str(std::str::from_utf8(item).expect("ASCII"));
                key.push_str(".npy");
                if let Some(c) = canon(&key, nt).filter(|k| npy(k)) {
                    lookup(&c)?;
                }
            }
        }
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn grammar() -> Grammar {
        Grammar {
            layers: vec!["roads".into(), "water".into()],
            marker: "ok".into(),
            pack: "pack.bin".into(),
            road: "roads.zst".into(),
            pack_mark: "#pack1".into(),
        }
    }

    #[test]
    fn reject_noncanonical_components_before_classification() {
        for name in [
            "",
            ".",
            "..",
            "bad/name",
            "bad\\name",
            "a b",
            "\u{7f}",
            "ŌK",
            &"a".repeat(256),
        ] {
            assert!(canon(name, false).is_none());
            assert!(canon(name, true).is_none());
        }
        for name in [
            "ok.",
            "ok:stream",
            "P~1",
            "COM9.a.npy",
            "coNin$.npy",
            "Lpt1",
        ] {
            assert!(canon(name, true).is_none());
            assert_eq!(canon(name, false).as_deref(), Some(name));
        }
        assert_eq!(canon("COM0.NPY", true).as_deref(), Some("com0.npy"));
    }

    #[test]
    fn release_shapes_and_suffixes() {
        for r in ["2020-01-31.0", "2099-12-01.99", "2026-02-31.1"] {
            assert!(release("overture", r));
        }
        for r in [
            "2019-01-01.0",
            "2026-13-01.0",
            "2026-01-32.0",
            "2026-01-01.001",
        ] {
            assert!(!release("overture", r));
        }
        assert!(release("chm", "v3-ml3-bcx0123456789"));
        assert!(!release("chm", "v3-ml3-bcx"));
        assert!(release("worldcover", "v200-2021"));
        assert_eq!(leaf("1.lanes.9.00.tmp", true), Some(("TMP", "LANES")));
        assert_eq!(leaf("1.lanes.9.00.old", true), None);
        assert_eq!(leaf("1.lanes.9.00.0.old", true), Some(("ASIDE", "LANES")));
        assert_eq!(leaf("1.lanes.9.00.0.old", false), None);
    }

    #[test]
    fn folder_fold_keeps_writer_names_only() {
        let g = grammar();
        let state = "v2/overture-pmt2/2026-11-18.0/roads.10/14/4823/6159.dec"
            .split('/')
            .fold(ROOT, |p, n| g.child(p, n, true, false));
        assert_eq!(
            state,
            ("ENTRY", Some("DEC"), 7, Some("overture-pmt"), Some("roads"))
        );
        assert_eq!(g.child(state, "roads.zst", false, false).0, "MEMBER");
        assert_eq!(g.child(state, "pack.bin", false, false), foreign(8));
        assert_eq!(g.child(state, "ok", true, false), foreign(8));
    }

    #[test]
    fn payload_respects_first_marker_line_and_nt_names() {
        let g = grammar();
        let mut names = Vec::new();
        let mut note = |name: &str| {
            names.push(name.to_owned());
            Result::<_, ()>::Ok(())
        };
        assert!(!g.payload("MIRROR", true, None, true, &mut note).unwrap());
        assert!(g
            .payload("MIRROR", true, Some(b"1\r\n#pack1\r\nx"), true, &mut note)
            .unwrap());
        assert!(g
            .payload(
                "MIRROR",
                true,
                Some(b"1\rX\r\ncon\n../z\nY\n"),
                true,
                &mut note
            )
            .unwrap());
        assert_eq!(names, ["pack.bin", "pack.bin", "x.npy", "y.npy"]);
    }
}
