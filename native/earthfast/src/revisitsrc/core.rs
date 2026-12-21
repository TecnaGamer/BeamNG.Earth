//! Source-install dependency graph for the revisit cache. Match the existing
//! textual rules, including imports inside functions and callers in comments.
//! Each source can be dropped as soon as its edges have been recorded.
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io;
use std::path::Path;

pub fn names(root: &Path) -> io::Result<Vec<String>> {
    let mut out = Vec::new();
    for entry in fs::read_dir(root)? {
        if let Ok(name) = entry?.file_name().into_string() {
            out.push(name);
        }
    }
    out.sort_unstable();
    Ok(out)
}

fn word(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}
fn produces(src: &str) -> bool {
    src.match_indices("revisit.").any(|(i, _)| {
        let rest = &src[i + "revisit.".len()..];
        (rest.starts_with("key(") || rest.starts_with("load(") || rest.starts_with("store("))
            && !src[..i].chars().next_back().is_some_and(word)
    }) || src
        .match_indices("_revisit_tile(")
        .any(|(i, _)| !src[..i].chars().next_back().is_some_and(word))
}

fn after<'a>(s: &'a str, keyword: &str) -> Option<&'a str> {
    let rest = s.strip_prefix(keyword)?;
    rest.starts_with([' ', '\t'])
        .then(|| rest.trim_start_matches([' ', '\t']))
}

fn imports(line: &str, edges: &mut Vec<String>) {
    let line = line.trim_start_matches([' ', '\t']);
    if let Some(s) = after(line, "import") {
        for entry in s.split('#').next().unwrap().split(',') {
            let name = entry.trim().split([' ', '.']).next().unwrap();
            if !name.is_empty() {
                edges.push(name.into());
            }
        }
    } else if let Some(s) = after(line, "from") {
        if !s.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_') {
            return;
        }
        let end = s.find(|c: char| !word(c) && c != '.').unwrap_or(s.len());
        let rest = s[end..].trim_start_matches([' ', '\t']);
        if rest.len() == s.len() - end {
            return;
        }
        if let Some(tail) = rest.strip_prefix("import") {
            if !tail.chars().next().is_some_and(word) {
                edges.push(s[..end].split('.').next().unwrap().into());
            }
        }
    }
}

pub fn closure(root: &Path, files: &[String], storage: &[String]) -> Vec<String> {
    let mut edges = HashMap::new();
    let mut todo = Vec::new();
    let mut src = String::new();
    for filename in files {
        let Some(module) = filename.strip_suffix(".py") else {
            continue;
        };
        src.clear();
        let Ok(mut file) = fs::File::open(root.join(filename)) else {
            continue;
        };
        if io::Read::read_to_string(&mut file, &mut src).is_err() {
            continue;
        }
        if module != "revisit" && produces(&src) {
            todo.push(module);
        }
        let mut imported = Vec::new();
        for line in src.split(['\n', '\r']) {
            imports(line, &mut imported);
        }
        edges.insert(module, imported);
    }
    let mut seen = HashSet::new();
    while let Some(module) = todo.pop() {
        if !seen.insert(module) {
            continue;
        }
        for edge in &edges[module] {
            if edges.contains_key(edge.as_str()) && !storage.contains(edge) {
                todo.push(edge.as_str());
            }
        }
    }
    seen.insert("revisit");
    let mut files: Vec<_> = seen.into_iter().map(|m| format!("{m}.py")).collect();
    files.sort_unstable();
    files
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn textual_call_boundaries() {
        for call in [
            "revisit.key(",
            "revisit.load(",
            "revisit.store(",
            "_revisit_tile(",
        ] {
            assert!(produces(&format!("# {call}")));
            for prefix in ["a", "_", "é", "1"] {
                assert!(!produces(&format!("{prefix}{call}")));
            }
        }
        assert!(!produces("revisit.load (x)"));
    }
    #[test]
    fn top_level_names_and_aliases() {
        let mut v = vec![];
        for line in [
            "  import one.x as abc, two  # , three",
            "from x.y import (z)",
            "\tfrom two importé",
            "from .rel import x",
            "from abc",
            "from mè import*",
        ] {
            imports(line, &mut v);
        }
        assert_eq!(v, ["one", "two", "x", "mè"]);
    }
}
