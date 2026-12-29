//! The digest and the readers on made-up folders. The launcher's own tests (ShaderStoreTest in server/tests/test_launcher_linux.py) go
//! through whole starts.
use super::*;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::process::Command;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::SystemTime;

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
        // (a case that failed can leave a folder nobody may read)
        for p in ["user/mods/shut", "user/mods/unpacked/own/shaders/shut"] {
            let _ = fs::set_permissions(self.path(p), fs::Permissions::from_mode(0o755));
        }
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
        "user/temp/shaders/pipelinecache.vk.db",
        "user/temp/beamngEarth/tiles/a.dae", // our world's tiles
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
        // (folders with many files: a shader counts there too)
        "game/lua/ge/a.hlsl",
        "game/ui/x/b.h",
        "game/gameplay/c.glsl",
        "game/locales/d.fx",
        "game/campaigns/e/f.HLSLI",
        "user/temp/beamngEarth/tiles/a.hlsl",
        "user/temp/shaders/a.spv",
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
    let mut i = f.inputs();
    i.libs.push(f.path("lib.so"));
    let absent = digest(&i, LIMITS).unwrap();
    f.write("lib.so", "x");
    let there = digest(&i, LIMITS).unwrap();
    assert!(last != absent && absent != there);
    let last = f.digest();
    f.write("user/mods/db.json", r#"{"mods":{"a":{"active":false}}}"#);
    assert_ne!(last, f.digest(), "a mod switched off");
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
    let before = f.digest();
    std::thread::sleep(Duration::from_millis(20));
    f.write("user/mods/unpacked/server/a", "x");
    fs::remove_dir_all(f.path("user/mods/unpacked/server")).unwrap();
    assert_ne!(before, f.digest(), "a whole folder of mods/unpacked");
}

#[test]
fn what_cannot_be_read_is_an_error() {
    let f = Folder::new();
    f.write("user/settings/settings.json", "{}");
    f.write("user/mods/db.json", "{}");
    f.write("user/mods/shut/a.zip", "x");
    f.write("user/mods/unpacked/own/shaders/shut/a.hlsl", "x");
    let mode = |p: &str, m: u32| {
        fs::set_permissions(f.path(p), fs::Permissions::from_mode(m)).unwrap();
    };
    f.digest();
    for (p, bad, what) in [
        ("user/mods/shut", 0o000, "a folder that cannot be listed"),
        ("user/mods/shut", 0o444, "entries that cannot be looked at"),
        (
            "user/mods/unpacked/own/shaders/shut",
            0o444,
            "the same in our mod",
        ),
        (
            "user/mods/unpacked/own/shaders/own/p.hlsl",
            0o000,
            "our shader",
        ),
        ("game/shaders/common/sky.hlsl", 0o000, "a patched file"),
        ("user/mods/db.json", 0o000, "the mod list"),
        ("user/settings/settings.json", 0o000, "the settings"),
    ] {
        let good = if f.path(p).is_dir() { 0o755 } else { 0o644 };
        mode(p, bad);
        if File::open(f.path(p)).is_ok() && bad == 0 {
            mode(p, good);
            return; // (run as root: nothing is shut)
        }
        let got = digest(&f.inputs(), LIMITS);
        mode(p, good);
        assert!(got.is_err(), "{what}");
        f.digest();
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

// --- whole sessions: begin, what the game leaves behind, end

const STARTED: &str = "Log started - ";
const SKIPPED: &str = "0.5|I|shaderCache| -noLoadShaderCache: skipping shader cache load\n";
const READY: &str = "10.0|D|GELua.core_modmanager.initDB| Notification : took 1ms to callback\n";
const SHUTDOWN: &str = "222.5|I|shutdown| This part of shutdown procedure took 1.33 seconds.\n";

fn now() -> i64 {
    let since = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH);
    since.unwrap().as_secs() as i64
}

impl Folder {
    fn begin(&self) -> Start {
        std::thread::sleep(Duration::from_millis(20)); // (a file's time moves in steps of a few ms)
        begin(&self.inputs(), true, LIMITS)
    }
    fn end(&self, s: &Start) -> Result<(), String> {
        std::thread::sleep(Duration::from_millis(20));
        end(
            &self.inputs(),
            s.before.as_ref().unwrap(),
            Some(0),
            true,
            LIMITS,
        )
    }
    /// A log's first line; the game started that many seconds ago (its mods are ready after 10).
    fn title(&self, ago: i64) -> String {
        static N: AtomicU32 = AtomicU32::new(0); // (two starts of this test lie within one second)
        let n = N.fetch_add(1, Ordering::Relaxed);
        let at = format!("@{}", now() - ago);
        let when = Command::new("date")
            .args(["-u", "-d", &at, "+%F %T +0000"])
            .output()
            .unwrap();
        let when = String::from_utf8(when.stdout).unwrap();
        format!(
            "0.1|D|logging| -- {STARTED}v 0.41.0.0 - x64 - build {n} - {} -----\n",
            when.trim()
        )
    }
    fn log(&self, text: &str) {
        let _ = fs::rename(self.path("user/beamng.log"), self.path("user/beamng.1.log"));
        self.write("user/beamng.log", text);
    }
    /// A session as it should be, but for the store.
    fn play(&self, s: &Start) {
        self.play_with(s, SHUTDOWN);
    }
    fn play_with(&self, s: &Start, last: &str) {
        let skipped = if s.proven { "" } else { SKIPPED };
        self.log(&format!("{}{skipped}{READY}{last}", self.title(10)));
        self.write("user/mods/db.json", r#"{"mods":{}}"#);
    }
    fn write_store(&self) {
        static N: AtomicU32 = AtomicU32::new(0);
        let n = N.fetch_add(1, Ordering::Relaxed);
        self.write(&format!("user/{STORE}"), &format!("built {n}"));
    }
    /// A start that ends well, so the next one is proven when nothing changes.
    fn good(&self) {
        let s = self.begin();
        self.play(&s);
        self.write_store();
        self.end(&s).unwrap();
    }
    /// The start under test, proven or not.
    fn start(&self, proven: bool) -> Start {
        self.good();
        if !proven {
            fs::remove_file(self.path("user").join(STAMP)).unwrap();
        }
        let s = self.begin();
        assert_eq!(s.proven, proven, "{}", s.why);
        s
    }
    /// It must be refused for this reason, and the next start is not proven.
    fn refused(&self, s: &Start, why: &str, case: &str) {
        let got = self.end(s).expect_err(case);
        assert!(got.contains(why), "{case}: {got}");
        assert!(!self.begin().proven, "{case}");
    }
    fn set_modified(&self, p: &str, at: i64) {
        let at = SystemTime::UNIX_EPOCH + Duration::from_secs(at as u64);
        File::open(self.path(p)).unwrap().set_modified(at).unwrap();
    }
}

#[test]
fn a_good_end_proves_the_next_start() {
    let f = Folder::new();
    let s = f.begin();
    assert!(!s.proven);
    f.play(&s);
    f.write_store();
    f.end(&s).unwrap();
    for wrote in [true, false] {
        let s = f.begin();
        assert!(s.proven, "{}", s.why);
        f.play(&s);
        if wrote {
            f.write_store();
        }
        f.end(&s).unwrap();
    }
    assert!(f.begin().proven);
    assert!(!f.begin().proven, "a stamp counts once");
}

#[test]
fn a_store_only_touched_in_the_session_is_not_its_own() {
    let f = Folder::new();
    let db = format!("user/{STORE}");
    let (path, old, kept) = (f.path(&db), f.path("old.db"), f.path("kept.db"));
    let mode = |m| fs::set_permissions(&path, fs::Permissions::from_mode(m)).unwrap();
    let chmod = || {
        mode(0o600);
        mode(0o644);
    };
    let link = || {
        let _ = fs::remove_file(&kept);
        fs::hard_link(&path, &kept).unwrap();
    };
    let there_and_back = || {
        let _ = fs::remove_file(&kept);
        fs::rename(&path, &kept).unwrap();
        fs::rename(&kept, &path).unwrap();
    };
    let older = || {
        fs::write(&old, "an older build").unwrap();
        f.set_modified("old.db", now() - 5000);
        fs::rename(&old, &path).unwrap();
    };
    let back_in_time = || f.set_modified(&db, now() - 5000);
    let cases: [(&str, &dyn Fn()); 5] = [
        ("chmod", &chmod),
        ("hard link", &link),
        ("renamed and back", &there_and_back),
        ("an older file put in its place", &older),
        ("only its time set", &back_in_time),
    ];
    for proven in [false, true] {
        for (case, touch) in &cases {
            let s = f.start(proven);
            f.play(&s);
            touch();
            f.refused(&s, "did not write its shader store", case);
        }
    }
    let s = f.start(false);
    f.play(&s);
    f.refused(
        &s,
        "did not write its shader store",
        "left as it was, and the start not proven",
    );
    let s = f.start(false);
    f.play(&s);
    f.write(&db, "");
    f.refused(&s, "left no shader store", "empty");
    // the clock was ahead when the old store was written: its time alone lies after the start
    f.good();
    f.set_modified(&db, now() + 5000);
    let s = f.begin();
    f.play(&s);
    chmod();
    f.refused(
        &s,
        "did not write its shader store",
        "an old store of the future",
    );
}

#[test]
fn a_store_changed_during_the_last_walk_is_not_the_recorded_one() {
    let f = Folder::new();
    // a pipe the digest reads last of the game's files: while the walk waits there, the store changes
    let pipe = f.path("pipe");
    let mut i = f.inputs();
    i.patched.push("../pipe".into());
    let feed = |change: Option<PathBuf>| {
        // (a new one each time: a process another test starts just now may still hold the last one open)
        let _ = fs::remove_file(&pipe);
        assert!(Command::new("mkfifo")
            .arg(&pipe)
            .status()
            .unwrap()
            .success());
        let pipe = pipe.clone();
        std::thread::spawn(move || {
            let mut p = fs::OpenOptions::new().write(true).open(pipe).unwrap();
            if let Some(db) = change {
                fs::write(db, "another game's").unwrap();
            }
            p.write_all(b"same").unwrap();
        })
    };
    for change in [false, true] {
        let one = feed(None);
        let s = begin(&i, true, LIMITS);
        one.join().unwrap();
        f.play(&s);
        f.write_store();
        std::thread::sleep(Duration::from_millis(20));
        let two = feed(change.then(|| f.path("user").join(STORE)));
        // (recorded, but as it was before the walk)
        end(&i, s.before.as_ref().unwrap(), Some(0), true, LIMITS).unwrap();
        two.join().unwrap();
        let three = feed(None);
        let next = begin(&i, true, LIMITS);
        three.join().unwrap();
        assert_eq!(next.proven, !change, "{}", next.why);
    }
}

#[test]
fn the_log_must_be_this_sessions_and_end_with_the_shutdown() {
    let f = Folder::new();
    let second = |f: &Folder| f.title(10);
    let far = "50.0|D|x| a line of the game\n".repeat(100_000); // (more than both ends that are read)
    for proven in [false, true] {
        let try_it = |case: &str, why: &str, play: &dyn Fn(&Start)| {
            let s = f.start(proven);
            play(&s);
            f.write_store();
            f.refused(&s, why, case);
        };
        let shutdown = "does not end with its own shutdown";
        let other = "another game was started meanwhile";
        try_it("ended by a crash with code 0", shutdown, &|s| {
            f.play_with(s, "222.5|I|x| the last line it could write\n");
        });
        try_it("a crash after the shutdown began", shutdown, &|s| {
            f.play_with(s, &format!("{SHUTDOWN}223.0|I|x| and then no more\n"));
        });
        try_it("another part's shutdown", shutdown, &|s| {
            f.play_with(s, "222.5|D|shutdown| Discord shutting down ...\n");
        });
        try_it("closed early", "closed early", &|s| {
            f.play_with(s, &SHUTDOWN.replace("222.5", "59.9"));
        });
        try_it("a second start line", other, &|s| {
            f.play_with(s, &format!("{}{SHUTDOWN}", second(&f)));
        });
        try_it("... only near the end of a long log", other, &|s| {
            f.play_with(s, &format!("{far}{}{SHUTDOWN}", second(&f)));
        });
        try_it("... only near the start of a long log", other, &|s| {
            f.play_with(s, &format!("{}{far}{SHUTDOWN}", second(&f)));
        });
        try_it("a whole second session after ours", other, &|s| {
            f.play(s);
            f.play(s);
        });
        try_it("the mods loaded twice", "loaded its mods again", &|s| {
            f.play_with(s, &format!("{READY}{SHUTDOWN}"));
        });
        try_it("no start time", "start's time", &|s| {
            f.play(s);
            let log = fs::read_to_string(f.path("user/beamng.log")).unwrap();
            f.write("user/beamng.log", &log.replace(" +0000", ""));
        });
        try_it(
            "a log that is none of the game's",
            "wrote no log of its own",
            &|s| {
                f.play(s);
                let log = fs::read_to_string(f.path("user/beamng.log")).unwrap();
                f.write("user/beamng.log", &log.replace(STARTED, ""));
            },
        );
        // no new log, and the older one is a copy of the last: only "the log is new" tells
        f.good();
        fs::copy(f.path("user/beamng.log"), f.path("user/beamng.1.log")).unwrap();
        if !proven {
            fs::remove_file(f.path("user").join(STAMP)).unwrap();
        }
        let s = f.begin();
        f.write_store();
        f.refused(
            &s,
            "wrote no log of its own",
            "the log is the last session's",
        );
        // no log at all
        let s = f.start(proven);
        fs::remove_file(f.path("user/beamng.log")).unwrap();
        f.write_store();
        f.refused(&s, "cannot be read", "no log at all");
        // a long session is no worse than a short one
        let s = f.start(proven);
        f.play_with(&s, &format!("{far}{SHUTDOWN}"));
        f.write_store();
        f.end(&s).unwrap();
    }
    let s = f.start(false);
    f.log(&format!("{}{READY}{SHUTDOWN}", f.title(10)));
    f.write("user/mods/db.json", "{}");
    f.write_store();
    f.refused(&s, "does not say that it skipped", "the flag not honoured");
}

#[test]
fn mods_that_moved_during_the_session() {
    let f = Folder::new();
    let why = "a mod was switched, added or removed";
    for proven in [false, true] {
        let s = f.start(proven);
        f.play(&s);
        f.write("user/mods/unpacked/own/shaders/own/p.hlsl", "swapped");
        f.write_store();
        f.refused(&s, "a mod changed while it ran", "our shader swapped");

        let s = f.start(proven);
        // the list was last written 90 s after the mods' start-up, its time set back by a tool
        f.log(&format!("{}{SKIPPED}{READY}{SHUTDOWN}", f.title(100)));
        f.write("user/mods/db.json", r#"{"mods":{}}"#);
        f.set_modified("user/mods/db.json", now() - 90);
        f.set_modified("user/mods", now() - 5000);
        f.write_store();
        f.refused(&s, why, "the list written later");

        let s = f.start(proven);
        f.play(&s);
        std::thread::sleep(Duration::from_millis(1100));
        f.write("user/mods/dropped.zip", "x");
        fs::remove_file(f.path("user/mods/dropped.zip")).unwrap();
        f.set_modified("user/mods", now() - 5000); // (as rsync or tar leave it)
        f.write_store();
        f.refused(&s, why, "put in and taken out, the folder's time set back");
    }
}

#[test]
fn how_the_process_ended() {
    let f = Folder::new();
    for (code, alone, why) in [
        (Some(1), true, "ended with code 1"),
        (None, true, "not known"),
        (Some(0), false, "another game still runs"),
    ] {
        let s = f.start(false);
        f.play(&s);
        f.write_store();
        let before = s.before.as_ref().unwrap();
        let got = end(&f.inputs(), before, code, alone, LIMITS).unwrap_err();
        assert!(got.contains(why), "{got}");
        assert!(!f.begin().proven);
    }
    f.good();
    let s = begin(&f.inputs(), false, LIMITS);
    assert!(
        !s.proven && s.before.is_none(),
        "another game runs before the start"
    );
    assert!(!f.begin().proven, "and the stamp is gone");
}
