//! The registry's fixed grammars use ASCII byte ranges. User-supplied asset
//! patterns are a separate format interpreted by Python's re in the binding.
pub const MAX_OPTIONS: usize = 16;
pub const MAX_TEXT: usize = 200;
pub const FIELDS: [(&str, usize); 5] = [
    ("name", 80),
    ("author", 40),
    ("summary", 400),
    ("licence", 300),
    ("note", 600),
];

pub fn id(s: &str) -> bool {
    (2..=41).contains(&s.len())
        && !s.starts_with('-')
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

fn name(s: &str) -> bool {
    s.bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.'))
}

pub fn repo(s: &str) -> bool {
    let Some((owner, project)) = s.split_once('/') else {
        return false;
    };
    (1..=39).contains(&owner.len())
        && !owner.starts_with('-')
        && owner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        && (1..=100).contains(&project.len())
        && name(project)
        && !project.contains("..")
}

/// Keep plain owner/name separate from GitHub web links. Only links may
/// include a path, a query or a fragment after the project.
pub fn pasted(text: &str) -> Option<&str> {
    let t = text
        .strip_prefix("https://")
        .or_else(|| text.strip_prefix("http://"))
        .unwrap_or(text);
    let t = t.strip_prefix("www.").unwrap_or(t);
    let value = if let Some(t) = t.strip_prefix("github.com/") {
        let (owner, project) = t.split_once('/')?;
        let project = project.split(['/', '?', '#']).next()?;
        if project.len() > 100 || t.contains('\n') {
            return None;
        }
        &t[..owner.len() + 1 + project.len()]
    } else {
        text
    };
    let value = value.strip_suffix(".git").unwrap_or(value);
    repo(value).then_some(value)
}

pub fn id_base(project: &str) -> String {
    let mut out = String::with_capacity(30);
    let mut dash = false;
    for b in project.bytes() {
        if b.is_ascii_alphanumeric() {
            if dash {
                out.push('-');
            }
            out.push(b.to_ascii_lowercase() as char);
            dash = false;
        } else {
            dash = !out.is_empty();
        }
    }
    out.truncate(30);
    match out.len() {
        0 => out.push_str("addon"),
        1 => out.push_str("-x"),
        _ => {}
    }
    out
}

pub fn zip(s: &str) -> bool {
    s.strip_suffix(".zip").is_some_and(|stem| {
        (1..=121).contains(&stem.len()) && stem.as_bytes()[0].is_ascii_alphanumeric() && name(stem)
    })
}

pub fn app(s: &str) -> bool {
    (1..=64).contains(&s.len())
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

pub fn sha(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

pub fn digest(s: &str) -> Option<String> {
    let hex = s.strip_prefix("sha256:")?;
    (hex.len() == 64 && hex.bytes().all(|b| b.is_ascii_hexdigit()))
        .then(|| hex.to_ascii_lowercase())
}

pub fn key(s: &str) -> bool {
    (1..=31).contains(&s.len())
        && s.as_bytes()[0].is_ascii_lowercase()
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

pub fn arg(s: &str) -> bool {
    let Some(s) = s.strip_prefix("--").or_else(|| s.strip_prefix('-')) else {
        return false;
    };
    (1..=41).contains(&s.len())
        && !s.starts_with('-')
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
}

pub fn env(s: &str) -> bool {
    s.strip_prefix("BNE_").is_some_and(|v| {
        (1..=40).contains(&v.len())
            && v.bytes()
                .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'_')
    })
}

fn endpoint(s: &str) -> Option<&str> {
    s.strip_prefix("http://127.0.0.1:")
        .or_else(|| s.strip_prefix("http://localhost:"))
}

fn port(s: &str) -> bool {
    (2..=5).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit())
}

pub fn origin(s: &str) -> bool {
    endpoint(s).is_some_and(port)
}

/// Validates the entire page both before and after option interpolation.
/// The only substitution is a port, never the host.
pub fn page(s: &str, template: bool) -> bool {
    let Some(rest) = endpoint(s) else {
        return false;
    };
    let value = match rest.split_once('/') {
        Some((v, path))
            if path.len() <= 100
                && path.bytes().all(|b| {
                    b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'~' | b'/' | b'-')
                }) =>
        {
            v
        }
        Some(_) => return false,
        None => rest,
    };
    port(value)
        || (template
            && value
                .strip_prefix('{')
                .and_then(|v| v.strip_suffix('}'))
                .is_some_and(key))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fixed_names() {
        assert!(id("a-") && !id("-a") && !id("A-"));
        assert!(zip("a.zip") && !zip("a.ZIP") && !zip("../a.zip"));
        assert!(app("a_b") && !app("a.b"));
        assert!(key("kA_2") && !key("K2"));
        assert!(arg("--a-1") && !arg("---x") && !arg("-_x"));
        assert!(env("BNE_PORT") && !env("PATH") && !env("BNE_a"));
    }
    #[test]
    fn repo_links() {
        assert_eq!(
            pasted("http://www.github.com/me/My.Repo.git/path#p"),
            Some("me/My.Repo")
        );
        for t in [
            "me/test/path",
            "https://evil.com/u/p",
            "a/b..c",
            "a/",
            "a/b\n",
            "github.com/a/b?foo\nbar",
        ] {
            assert_eq!(pasted(t), None);
        }
        assert_eq!(id_base("._One_..Two-"), "one-two");
        assert_eq!(id_base("X"), "x-x");
        assert_eq!(id_base("-_"), "addon");
    }
    #[test]
    fn localhost_only() {
        assert!(origin("http://localhost:01"));
        assert!(page("http://127.0.0.1:{port}/my/files-1", true));
        assert!(!page("http://127.0.0.1:{port}/my/files-1", false));
        for p in [
            "http://localhost:١١",
            "http://localhost:10@elsewhere",
            "https://localhost:10/",
            "http://localhost:11?a",
            "http://localhost:123456",
            "http://localhost:11/é",
        ] {
            assert!(!page(p, true));
            assert!(!origin(p));
        }
    }
    #[test]
    fn reviewed_hex() {
        assert!(sha(&"a".repeat(64)));
        assert!(!sha(&"A".repeat(64)));
        assert_eq!(
            digest(&format!("sha256:{}", "A".repeat(64))),
            Some("a".repeat(64))
        );
        assert!(digest("sha256:a").is_none());
    }
}
