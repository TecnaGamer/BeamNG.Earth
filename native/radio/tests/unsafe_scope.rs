use std::{fs, path::Path};

#[test]
fn only_interface_enumeration_can_override_unsafe_code() {
    fn scan(dir: &Path, source_root: &Path, overrides: &mut Vec<String>) {
        for entry in fs::read_dir(dir).unwrap() {
            let path = entry.unwrap().path();
            if path.is_dir() {
                scan(&path, source_root, overrides);
            } else if path.extension().is_some_and(|ext| ext == "rs") {
                let source: String = fs::read_to_string(&path)
                    .unwrap()
                    .chars()
                    .filter(|c| !c.is_whitespace())
                    .collect();
                for level in ["allow(", "expect("] {
                    for (at, _) in source.match_indices(level) {
                        // Read the lint names before an optional reason string.
                        let lints = source[at + level.len()..].split(')').next().unwrap();
                        if lints.split(',').any(|lint| lint == "unsafe_code") {
                            overrides.push(path.strip_prefix(source_root).unwrap().display().to_string());
                        }
                    }
                }
            }
        }
    }

    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let system = Path::new("urlrule").join("system.rs");
    let mut overrides = Vec::new();
    scan(&root, &root, &mut overrides);
    assert_eq!(overrides, [system.display().to_string()]);
    let source: String = fs::read_to_string(root.join(system))
        .unwrap()
        .chars()
        .filter(|c| !c.is_whitespace())
        .collect();
    assert!(source.contains("#[allow(unsafe_code)]modinterfaces;"));
}
