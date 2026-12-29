//! The digest and the readers on made-up folders. The launcher's own tests (ShaderStoreTest in server/tests/test_launcher_linux.py) go
//! through whole starts.
use super::*;
use std::os::unix::fs::symlink;
use std::sync::atomic::{AtomicU32, Ordering};

const LIMITS: Limits = Limits {
    files: 10_000,
    time: Duration::from_secs(20),
};

struct Folder(PathBuf);

impl Folder {
    fn new() -> Self {
        static N: AtomicU32 = AtomicU32::new(0);
        let n = N.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!("shader-stamp-{}-{n}", std::process::id()));
        fs::create_dir_all(&p).unwrap();
        let f = Self(p);
        for (path, text) in [
            ("game/BinLinux/BeamNG.drive.x64", "program"),
            ("game/shaders/common/sky.hlsl", "sky"),
            ("game/lua/a.lua", "a"),
            ("user/mods/a.zip", "zip"),
            ("user/mods/unpacked/own/shaders/own/p.hlsl", "own"),
            ("user/mods/unpacked/own/art/x.json", "x"),
        ] {
            f.write(path, text);
        }
        f
    }
    fn path(&self, p: &str) -> PathBuf {
        self.0.join(p)
    }
    fn write(&self, p: &str, text: &str) {
        let p = self.path(p);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, text).unwrap();
    }
    fn inputs(&self) -> Inputs {
        Inputs {
            game: self.path("game"),
            user: self.path("user"),
            own_mod: "own".into(),
            patched: vec!["shaders/common/sky.hlsl".into()],
            words: vec![b"game".to_vec()],
            libs: vec![],
        }
    }
    fn digest(&self) -> [u8; 32] {
        digest(&self.inputs(), LIMITS).unwrap()
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn every_input_moves_the_digest_and_nothing_else_does() {
    let f = Folder::new();
    let mut last = f.digest();
    assert_eq!(last, f.digest());
    for p in [
        "game/lua/a.lua",                  // no shaders there
        "user/temp/shaders/shaders.vk.db", // the store itself
        "user/temp/beamngEarth/tiles/a.h", // our world's tiles
        "user/temp/art/terrainMaterialCache/a.dds",
        "user/mods/unpacked/own/art/x.json", // our own mod writes there while playing
        "user/settings/other.json",
        "user/levels/x/terrain.ter",
    ] {
        f.write(p, "changed while playing");
        assert_eq!(last, f.digest(), "{p}");
    }
    for p in [
        "game/BinLinux/BeamNG.drive.x64",
        "game/integrity.json",
        "game/content/new.zip",
        "game/shaders/common/sky.hlsl",
        "user/shaders/loose.txt",
        "user/levels/x/y.hlsl",
        "user/temp/other/made.hlsl",
        "user/mods/a.zip",
        "user/mods/repo/b.zip",
        "user/mods/multiplayer/c.zip",
        "user/mods/unpacked/other/any.lua",
        "user/mods/unpacked/own/shaders/own/p.hlsl",
        "user/mods/unpacked/own/levels/z.HLSL",
    ] {
        f.write(p, "changed");
        let now = f.digest();
        assert_ne!(last, now, "{p}");
        last = now;
    }
    let mut i = f.inputs();
    i.words.push(b"-gfx".to_vec());
    assert_ne!(last, digest(&i, LIMITS).unwrap());
}

#[test]
fn added_and_removed_again_shows_in_the_folders_time() {
    let f = Folder::new();
    f.write("user/mods/multiplayer/keep.zip", "x");
    f.write("user/shaders/keep.hlsl", "x");
    for p in [
        "user/mods/multiplayer/server.zip",
        "user/mods/unpacked/other/a",
        "user/shaders/a.hlsl",
    ] {
        let before = f.digest();
        std::thread::sleep(Duration::from_millis(20));
        f.write(p, "x");
        fs::remove_file(f.path(p)).unwrap();
        assert_ne!(before, f.digest(), "{p}");
    }
}

#[test]
fn same_size_and_time_but_other_bytes_shows() {
    let f = Folder::new();
    let p = "user/mods/a.zip";
    let before = f.digest();
    let m = fs::metadata(f.path(p)).unwrap();
    std::thread::sleep(Duration::from_millis(20));
    f.write(p, "ZIP");
    File::open(f.path(p))
        .unwrap()
        .set_modified(m.modified().unwrap())
        .unwrap();
    assert_ne!(before, f.digest(), "the change time cannot be set back");
}

#[test]
fn links_are_followed_and_a_loop_or_too_much_is_an_error() {
    let f = Folder::new();
    f.write("elsewhere/b.zip", "x");
    let before = f.digest();
    symlink(f.path("elsewhere"), f.path("user/mods/linked")).unwrap();
    let linked = f.digest();
    assert_ne!(before, linked);
    f.write("elsewhere/b.zip", "changed");
    assert_ne!(linked, f.digest());
    symlink(f.path("nowhere"), f.path("user/mods/broken.zip")).unwrap();
    f.digest();
    let few = Limits { files: 3, ..LIMITS };
    assert!(digest(&f.inputs(), few).is_err());
    let slow = Limits {
        time: Duration::ZERO,
        ..LIMITS
    };
    assert!(digest(&f.inputs(), slow).is_err());
    symlink(f.path("user/mods"), f.path("user/mods/round")).unwrap();
    assert!(digest(&f.inputs(), LIMITS).is_err());
}

#[test]
fn mod_list_counts_only_what_is_off() {
    let f = Folder::new();
    let list = |text: &str| {
        f.write("user/mods/db.json", text);
        mods_off(&f.path("user"))
    };
    assert!(mods_off(&f.path("user")).unwrap().is_empty());
    assert!(list(r#"{"header":{},"mods":[]}"#).unwrap().is_empty());
    assert!(
        list(r#"{"mods":{"a":{"active":true,"dateAdded":1},"b":{}}}"#)
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        list(r#"{"mods":{"b":{"active":false},"a":{"active":false}}}"#).unwrap(),
        ["a", "b"]
    );
    for bad in ["", "{", "[]", r#"{"mods":[1]}"#, r#"{"mods":3}"#] {
        assert!(list(bad).is_err(), "{bad}");
    }
}

#[test]
fn log_times() {
    assert_eq!(stamp_time("1970-01-01 00:00:00 +0000"), Some(0));
    assert_eq!(stamp_time("2026-12-29 07:29:49 -0500"), Some(1_798_547_389));
    assert_eq!(stamp_time("2024-02-29 23:59:59 +0530"), Some(1_709_231_399));
    for bad in [
        "",
        "2026-12-29",
        "2026-12-29 07:29:49",
        "2026-13-29 07:29:49 -0500",
        "a-b-c 1:2:3 -0500",
        "2026-12-29 07:29 -0500",
        "2026-12-29 07:29:49 é500",
    ] {
        assert_eq!(stamp_time(bad), None, "{bad}");
    }
}
