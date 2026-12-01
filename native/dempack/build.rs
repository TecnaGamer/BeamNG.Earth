use sha2::{Digest, Sha256};
use std::fs;
use std::path::Path;
use std::process::Command;

fn git(args: &[&str]) -> String {
    let result = Command::new("git")
        .args(["--no-optional-locks", "-c", "core.fsmonitor=false"])
        .args(args)
        .output()
        .expect("run git for dempack build provenance");
    assert!(result.status.success(), "git {args:?} failed");
    String::from_utf8(result.stdout).expect("Git output must be UTF-8")
}

fn main() {
    let head = git(&["rev-parse", "HEAD"]);
    let paths = ["./", "../earthfast/src/dsm_kernel.rs"];
    let dirty = !git(&[
        "status",
        "--porcelain",
        "--untracked-files=no",
        "--",
        paths[0],
        paths[1],
    ])
    .is_empty();
    println!("cargo:rustc-env=DEMPACK_GIT_HEAD={}", head.trim());
    println!("cargo:rustc-env=DEMPACK_GIT_DIRTY={dirty}");
    for item in ["HEAD", "index", "packed-refs"] {
        let path = git(&["rev-parse", "--path-format=absolute", "--git-path", item]);
        if Path::new(path.trim()).exists() {
            println!("cargo:rerun-if-changed={}", path.trim());
        }
    }
    let head_path = git(&["rev-parse", "--symbolic-full-name", "HEAD"]);
    if head_path.starts_with("refs/") {
        let path = git(&[
            "rev-parse",
            "--path-format=absolute",
            "--git-path",
            head_path.trim(),
        ]);
        if Path::new(path.trim()).exists() {
            println!("cargo:rerun-if-changed={}", path.trim());
        }
    }
    let root = git(&["rev-parse", "--show-toplevel"]);
    for path in
        git(&["ls-files", "--full-name", "-z", "--", paths[0], paths[1]]).split_terminator('\0')
    {
        let path = Path::new(root.trim()).join(path);
        if path.is_file() {
            println!("cargo:rerun-if-changed={}", path.display());
        }
    }
    println!("cargo:rerun-if-changed=src");

    // A dirty rebuild can have different Rust sources at the same Git HEAD.
    // Bind progress records to the implementation as well as the manifest recipe.
    let mut files: Vec<_> = fs::read_dir("src")
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|path| path.extension().is_some_and(|ext| ext == "rs"))
        .collect();
    files.extend(
        [
            "Cargo.toml",
            "Cargo.lock",
            "build.rs",
            "../earthfast/src/dsm_kernel.rs",
        ]
        .map(Into::into),
    );
    files.sort();
    let mut hash = Sha256::new();
    for path in files {
        println!("cargo:rerun-if-changed={}", path.display());
        let data = fs::read(path).unwrap();
        hash.update((data.len() as u64).to_le_bytes());
        hash.update(data);
    }
    println!("cargo:rustc-env=DEMPACK_SOURCE_HASH={:x}", hash.finalize());
}
