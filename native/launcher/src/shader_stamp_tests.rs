//! The digest and the readers on made-up folders. The launcher's own tests (ShaderStoreTest in server/tests/test_launcher_linux.py) go
//! through whole starts.
use super::*;
use std::cell::Cell;
use std::os::unix::fs::{symlink, FileExt, PermissionsExt};
use std::process::Command;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::SystemTime;

const LIMITS: Limits = Limits {
    files: 10_000,
    time: Duration::from_secs(20),
};

const STORE: &str = "temp/shaders/shaders.vk.db";
const STAMP: &str = "temp/shaders/shaders.vk.db.bnge-stamp";

/// begin with a question that never fails (the one that does has its own test).
fn begin(i: &Inputs, alone: impl FnOnce() -> bool, limits: Limits) -> Start {
    super::begin(i, || Ok::<_, std::convert::Infallible>(alone()), limits).unwrap()
}

thread_local! {
    /// For this test's thread every file has the same times: only sizes and bytes can tell two files apart.
    pub static NO_TIMES: Cell<bool> = const { Cell::new(false) };
}

fn far() -> Instant {
    Instant::now() + LIMITS.time
}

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
        fs::create_dir(f.path("base")).unwrap();
        symlink("../user", f.path("base/current")).unwrap();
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
            words: self.words(&["game", "-userpath", "{}/base"]),
            libs: vec![],
            cards: self.path("cards"),
        }
    }
    fn words(&self, words: &[&str]) -> Vec<Vec<u8>> {
        let root = self.0.to_str().unwrap();
        words
            .iter()
            .map(|w| w.replace("{}", root).into_bytes())
            .collect()
    }
    fn digest(&self) -> [u8; 32] {
        digest(&self.inputs(), LIMITS).unwrap()
    }
    fn text(&self, p: &str) -> String {
        fs::read_to_string(self.path(p)).unwrap()
    }
    fn there(&self, p: &str) -> bool {
        fs::symlink_metadata(self.path(p)).is_ok()
    }
    fn pipe(&self, p: &str) {
        let _ = fs::remove_file(self.path(p));
        fs::create_dir_all(self.path(p).parent().unwrap()).unwrap();
        let made = Command::new("mkfifo").arg(self.path(p)).status();
        assert!(made.unwrap().success());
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
fn bytes_count_where_no_time_tells() {
    let f = Folder::new();
    NO_TIMES.set(true);
    let mut last = f.digest();
    for (p, text) in [
        ("game/shaders/common/sky.hlsl", "SKY"),
        ("user/mods/unpacked/own/shaders/own/p.hlsl", "OWN"),
    ] {
        f.write(p, text);
        let now = f.digest();
        assert_ne!(last, now, "{p}");
        last = now;
    }
    // (any other file: only its size and times are looked at)
    f.write("user/mods/a.zip", "ZIP");
    assert_eq!(last, f.digest());
    NO_TIMES.set(false);
}

#[test]
fn a_link_over_a_further_link_or_swapped_and_put_back() {
    let f = Folder::new();
    for (p, text) in [
        ("disk/new/p.hlsl", "own"),
        ("disk/old/p.hlsl", "old"),
        ("disk/mods/b.zip", "x"),
    ] {
        f.write(p, text);
    }
    let own = f.path("user/mods/unpacked/own/shaders/own/p.hlsl");
    let active = f.path("disk/active");
    symlink("new", &active).unwrap();
    for (link, target, plain) in [
        (
            own.clone(),
            active.join("p.hlsl"),
            f.path("disk/new/p.hlsl"),
        ),
        (
            own.clone(),
            "../../../../../../disk/active/p.hlsl".into(),
            "../../../../../../disk/new/p.hlsl".into(),
        ),
        (
            f.path("user/mods/more"),
            active.clone(),
            f.path("disk/mods"),
        ),
        (
            f.path("user/levels/x"),
            active.join("../mods"),
            f.path("disk/new/../mods"),
        ),
    ] {
        let point = |to: &Path| {
            let _ = fs::remove_file(&link);
            fs::create_dir_all(link.parent().unwrap()).unwrap();
            symlink(to, &link).unwrap();
        };
        point(&target);
        let got = digest(&f.inputs(), LIMITS).unwrap_err().to_string();
        assert!(got.contains("over a further link"), "{got}");
        point(&plain);
        let before = f.digest();
        assert_eq!(before, f.digest());
        // elsewhere for a while, and back
        std::thread::sleep(Duration::from_millis(20));
        point(&f.path("disk/old"));
        point(&plain);
        assert_ne!(before, f.digest(), "{}", link.display());
    }
    // a relative link in a folder that is reached through a link counts from where it really lies
    symlink("../active/p.hlsl", f.path("disk/mods/in.zip")).unwrap();
    let got = digest(&f.inputs(), LIMITS).unwrap_err().to_string();
    assert!(got.contains("over a further link"), "{got}");
    fs::remove_file(f.path("disk/mods/in.zip")).unwrap();
    // the folders themselves: a player's mods on another disk
    for p in ["user/mods/unpacked", "user/mods", "game"] {
        let away = f.path("disk").join(p.replace('/', "-"));
        fs::rename(f.path(p), &away).unwrap();
        symlink(&away, f.path(p)).unwrap();
        let before = f.digest();
        std::thread::sleep(Duration::from_millis(20));
        fs::remove_file(f.path(p)).unwrap();
        symlink(&away, f.path(p)).unwrap();
        assert_ne!(before, f.digest(), "{p}");
    }
    f.good();
    assert!(f.begin().proven);
}

#[test]
fn the_folder_the_game_uses_is_the_one_looked_at() {
    let f = Folder::new();
    let words = |w: &[&str]| {
        let mut i = f.inputs();
        i.words = f.words(w);
        digest(&i, LIMITS)
    };
    f.write("other/current/a", "x");
    fs::create_dir(f.path("none")).unwrap();
    words(&["game", "-userpath", "{}/base", "-USERPATH", "{}/base"]).unwrap();
    // (right from the launcher's folder, but the game starts in its own)
    let up = std::env::current_dir().unwrap().components().count() - 1;
    let from_here = format!("{}.{{}}/base", "../".repeat(up));
    assert!(Path::new(&from_here.replace("{}", f.0.to_str().unwrap())).is_dir());
    for bad in [
        &["game"][..],
        &["game", "-userpath"],
        &["game", "-userpath", "base"],
        &["game", "-userpath={}/other", "{}/base"],
        &["game", "-userpath", "{}/base", "-UserPath", "{}/other"],
        &["game", "-userpath", &from_here],
        &["game", "-userpath", "{}/other"],
        &["game", "-userpath", "{}/none"],
        &["game", "-userpath", "{}/user"],
        &["game", "-userpath", "{}/base", "-userpath", "{}/other"],
    ] {
        assert!(words(bad).is_err(), "{bad:?}");
    }
    // the same command line, but "current" is another profile now; and only for the length of a session
    f.good();
    let current = f.path("base/current");
    let point = |to: &str| {
        fs::remove_file(&current).unwrap();
        symlink(to, &current).unwrap();
    };
    point("../other/current");
    let kept = [STORE, STAMP].map(|p| f.text(&format!("user/{p}")));
    let s = f.begin();
    assert!(!s.proven && s.record.is_none());
    assert!(s.why.contains("another user folder"), "{}", s.why);
    assert!(f.there(&format!("user/{STAMP}")) && f.there(&format!("user/{STORE}")));
    let now = [STORE, STAMP].map(|p| f.text(&format!("user/{p}")));
    assert_eq!(kept, now, "not a folder of this game: nothing touched");
    point("../user");
    let mut s = f.start(true);
    point("../other/current");
    point("../user");
    f.play(&mut s);
    f.write_store();
    f.refused(s, "changed while it ran", "another profile meanwhile");
}

#[test]
fn only_plain_files_are_read_and_nothing_blocks() {
    let f = Folder::new();
    let refused = |case: &str| {
        let got = digest(&f.inputs(), LIMITS).expect_err(case).to_string();
        assert!(
            got.contains("no plain file") || got.contains("too large"),
            "{case}: {got}"
        );
    };
    let own = "user/mods/unpacked/own/shaders/own/p.hlsl";
    let sky = "game/shaders/common/sky.hlsl";
    let (list, settings) = ("user/mods/db.json", "user/settings/settings.json");
    f.write(list, "{}");
    f.write(settings, "{}");
    f.write("user/shaders/loose.hlsl", "x");
    f.digest();
    for p in [
        own,
        sky,
        list,
        settings,
        "user/mods/a.zip",
        "user/shaders/loose.hlsl",
    ] {
        let kept = f.text(p);
        f.pipe(p);
        refused(p);
        fs::remove_file(f.path(p)).unwrap();
        f.write(p, &kept);
    }
    for p in [own, sky, list, settings] {
        let kept = f.text(p);
        let big = File::create(f.path(p)).unwrap();
        big.set_len(BYTES_MAX + 1).unwrap();
        refused(p);
        f.write(p, &kept);
    }
    f.digest();
    for log in ["user/beamng.log", "user/beamng.1.log"] {
        f.pipe(log);
        let s = f.begin();
        assert!(!s.proven && s.record.is_none(), "{log}: {}", s.why);
        fs::remove_file(f.path(log)).unwrap();
        let mut s = f.begin();
        f.play(&mut s);
        f.write_store();
        f.pipe(log);
        f.refused(s, "cannot be read", log);
        fs::remove_file(f.path(log)).unwrap();
    }
    // (put there after the look at the names)
    f.pipe(&format!("user/{STAMP}"));
    let place = Place::open(&f.path("user"), true).unwrap();
    assert!(place.open_file(super::STAMP).is_err());
}

#[test]
fn a_device_without_end_is_not_read() {
    let f = Folder::new();
    symlink("/dev/zero", f.path("user/mods/unpacked/own/shaders/z.hlsl")).unwrap();
    assert!(digest(&f.inputs(), LIMITS).is_err());
}

#[test]
fn a_folder_is_counted_while_it_is_listed() {
    let f = Folder::new();
    for n in 0..30 {
        f.write(&format!("many/{n}"), "x");
    }
    let few = Limits {
        files: 20,
        ..LIMITS
    };
    let mut w = Walk::new(few);
    let got = w.folder(&f.path("many"), b"many", Take::Everything, 0, &["1"]);
    assert!(got.unwrap_err().to_string().contains("too many files"));
    assert_eq!(
        w.hash.finalize(),
        Sha256::new().finalize(),
        "no entry was looked at before the end of the list"
    );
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
fn the_time_is_looked_at_for_every_entry_and_every_piece_of_a_file() {
    let f = Folder::new();
    let (user, rel) = (f.path("user"), "user/mods/unpacked/own/shaders/own/p.hlsl");
    let big = File::create(f.path(rel)).unwrap();
    big.set_len(PIECE * 2).unwrap();
    let meta = big.metadata().unwrap();
    // (the folder was listed in time, then the time was over)
    let mut w = Walk::new(LIMITS);
    w.until = Instant::now();
    std::thread::sleep(Duration::from_millis(2));
    for (case, got) in [
        (
            "an entry",
            w.entry(&f.path(rel), b"p", meta.file_type(), Take::Everything, 0),
        ),
        (
            "a list of which nothing is wanted",
            w.folder(&f.path("base"), b"b", Take::Everything, 0, &["current"]),
        ),
        (
            "our shader's bytes",
            w.file(&f.path(rel), b"p", &meta, true),
        ),
        ("the mod list", {
            f.write("user/mods/db.json", "{}");
            mods_off(&user, w.until).map(drop)
        }),
    ] {
        assert_eq!(got.expect_err(case).to_string(), "too slow", "{case}");
    }
}

#[test]
fn mod_list_counts_only_what_is_off() {
    let f = Folder::new();
    let list = |text: &str| {
        f.write("user/mods/db.json", text);
        mods_off(&f.path("user"), far())
    };
    assert!(mods_off(&f.path("user"), far()).unwrap().is_empty());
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

/// The process the launcher spawned, the game's in it, and one that comes from somewhere else.
const OURS: u32 = 100;
const GAME: u32 = 107;
const OTHER: u32 = 900;

impl Folder {
    fn begin(&self) -> Start {
        std::thread::sleep(Duration::from_millis(20)); // (a file's time moves in steps of a few ms)
        for (pid, parent) in [(OURS, 50), (103, OURS), (GAME, 103), (OTHER, 1), (50, 1)] {
            self.process(pid, parent);
        }
        begin(&self.inputs(), || true, LIMITS)
    }
    fn process(&self, pid: u32, parent: u32) {
        let text = format!("{pid} (Beam) 1 (x NG) S {parent} 7 7 0");
        self.write(&format!("proc/{pid}/stat"), &text);
    }
    /// One look, that many seconds after the last one.
    fn after(&self, s: &mut Start, gap: f64, runs: bool, games: &[u32]) {
        let r = s.record.as_mut().unwrap();
        let first = r.looked.is_none();
        let from = r.looked.unwrap_or(1000.) + gap;
        let look = Look {
            ours: runs.then_some(OURS),
            games,
            seen: !games.is_empty(),
            from,
            to: from,
            proc: &self.path("proc"),
        };
        if first {
            r.started(&look);
        } else {
            r.look(&look);
        }
    }
    fn look(&self, s: &mut Start, runs: bool, games: &[u32]) {
        self.after(s, 3., runs, games);
    }
    fn finish(&self, s: &Start, code: Option<i32>) -> Result<(), String> {
        end(&self.inputs(), s.record.as_ref().unwrap(), code, LIMITS)
    }
    /// The game is gone, the launcher sees it, the session is recorded.
    fn end(&self, s: &mut Start) -> Result<(), String> {
        std::thread::sleep(Duration::from_millis(20));
        self.look(s, false, &[]);
        self.finish(s, Some(0))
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
        if self.there("user/beamng.log") {
            fs::rename(self.path("user/beamng.log"), self.path("user/beamng.1.log")).unwrap();
        }
        self.write("user/beamng.log", text);
    }
    /// The start is known to run, and a session as it should be, but for the store.
    fn play(&self, s: &mut Start) {
        self.play_with(s, SHUTDOWN);
    }
    fn play_with(&self, s: &mut Start, last: &str) {
        self.look(s, true, &[GAME]);
        assert!(!self.there(&format!("user/{STORE}")), "the old one is gone");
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
        let mut s = self.begin();
        self.play(&mut s);
        self.write_store();
        self.end(&mut s).unwrap();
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
    fn refused(&self, mut s: Start, why: &str, case: &str) {
        let got = self.end(&mut s).expect_err(case);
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
    f.good();
    for _ in 0..2 {
        let mut s = f.begin();
        assert!(s.proven, "{}", s.why);
        f.play(&mut s);
        f.write_store();
        f.end(&mut s).unwrap();
    }
    assert!(f.begin().proven);
    assert!(!f.begin().proven, "a stamp counts once");
}

#[test]
fn a_store_there_at_the_end_was_written_in_the_session() {
    let f = Folder::new();
    let db = format!("user/{STORE}");
    f.good();
    f.write("user/temp/shaders/pipelinecache.vk.db", "pipelines");
    for proven in [false, true] {
        // (whatever a tool does to times: there is no old store it could make look new)
        let mut s = f.start(proven);
        f.play(&mut s);
        f.refused(s, "left no shader store", "the game wrote none");
        let mut s = f.start(proven);
        f.play(&mut s);
        f.write(&db, "");
        f.refused(s, "left no shader store", "empty");
        // somebody's, put there before the start was known to run
        let mut s = f.start(proven);
        f.write(&db, "somebody's");
        f.play(&mut s);
        f.refused(s, "left no shader store", "not the game's");
    }
    assert_eq!(f.text("user/temp/shaders/pipelinecache.vk.db"), "pipelines");
}

#[test]
fn before_the_start_runs_only_the_stamp_is_touched() {
    let f = Folder::new();
    let (db, stamp) = (format!("user/{STORE}"), format!("user/{STAMP}"));
    let few = Limits { files: 3, ..LIMITS };
    for (case, limits, alone, recorded) in [
        ("a start with the flag", LIMITS, true, true),
        ("not everything checked", few, true, false),
        ("another game", LIMITS, false, false),
    ] {
        f.good();
        let kept = (f.text(&db), f.file_id(&db));
        fs::remove_file(f.path(&stamp)).unwrap();
        fs::write(f.path(&stamp), "x").unwrap();
        let s = begin(&f.inputs(), || alone, limits);
        assert!(!s.proven, "{case}");
        assert_eq!(s.record.is_some(), recorded, "{case}");
        assert_eq!(kept, (f.text(&db), f.file_id(&db)), "{case}");
        assert_eq!(f.names("user/temp/shaders"), ["shaders.vk.db"], "{case}");
    }
}

impl Folder {
    fn file_id(&self, p: &str) -> u64 {
        fs::symlink_metadata(self.path(p)).unwrap().ino()
    }
    fn names(&self, p: &str) -> Vec<String> {
        let all = fs::read_dir(self.path(p)).unwrap();
        let mut all: Vec<_> = all
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
        all.sort();
        all
    }
}

#[test]
fn a_store_that_cannot_be_deleted() {
    let f = Folder::new();
    f.write_store();
    let mut s = f.begin();
    let folder = f.path("user/temp/shaders");
    let mode = |m| fs::set_permissions(&folder, fs::Permissions::from_mode(m)).unwrap();
    mode(0o555);
    let root = File::create_new(folder.join("x")).is_ok();
    f.look(&mut s, true, &[GAME]);
    mode(0o755);
    if !root {
        f.refused(s, "cannot be deleted", "its folder is shut");
    }
}

/// Outside review F9: a second name of the old store.
#[test]
fn a_second_hard_link_of_the_old_store() {
    let f = Folder::new();
    let db = format!("user/{STORE}");
    for name in ["bnge-aside", "copy"] {
        for wrote in [false, true] {
            let other = format!("{db}.{name}");
            f.write(&db, "old build");
            fs::hard_link(f.path(&db), f.path(&other)).unwrap();
            let mut s = f.begin();
            assert!(!s.proven);
            f.play(&mut s);
            if wrote {
                f.write_store();
                f.end(&mut s).unwrap();
                assert!(f.begin().proven);
            } else {
                f.refused(s, "left no shader store", name);
            }
            assert_eq!(f.text(&other), "old build");
            fs::remove_file(f.path(&other)).unwrap();
        }
    }
}

/// Outside review F10: the store's folder changes under us. Only the one opened before the start is ever touched.
#[test]
fn the_folder_swapped_for_another_profiles() {
    let f = Folder::new();
    let (db, stamp) = (format!("user/{STORE}"), format!("user/{STAMP}"));
    let (ours, away) = (f.path("user/temp/shaders"), f.path("away"));
    f.write("b/shaders.vk.db", "another profile's");
    f.write("b/shaders.vk.db.bnge-stamp", "theirs");
    let kept = || {
        (
            f.names("b"),
            f.file_id("b/shaders.vk.db"),
            f.text("b/shaders.vk.db"),
        )
    };
    let before = kept();
    let swap = || {
        fs::rename(&ours, &away).unwrap();
        symlink(f.path("b"), &ours).unwrap();
    };
    let back = || {
        fs::remove_file(&ours).unwrap();
        fs::rename(&away, &ours).unwrap();
    };
    // while the walk is on, by the question for other games
    f.good();
    fs::remove_file(f.path(&stamp)).unwrap();
    std::thread::sleep(Duration::from_millis(20));
    let mut s = begin(
        &f.inputs(),
        || {
            swap();
            true
        },
        LIMITS,
    );
    f.look(&mut s, true, &[GAME]);
    assert!(!away.join("shaders.vk.db").exists(), "ours went");
    f.log(&format!("{}{READY}{SHUTDOWN}", f.title(10)));
    f.write("user/mods/db.json", r#"{"mods":{}}"#);
    let got = f.end(&mut s).unwrap_err();
    assert!(got.contains("left no shader store"), "{got}");
    assert_eq!(before, kept());
    // the same, and there is a store in ours (a link in temp is an input of its own)
    fs::write(away.join("shaders.vk.db"), "ours").unwrap();
    let got = f.end(&mut s).unwrap_err();
    assert!(got.contains("changed while it ran"), "{got}");
    assert_eq!(before, kept());
    back();
    // in the session, by a link or by another plain folder
    for link in [true, false] {
        let mut s = f.start(false);
        f.play(&mut s);
        f.write_store();
        if link {
            swap();
        } else {
            fs::rename(&ours, &away).unwrap();
            f.write(&db, "somebody's");
        }
        let got = f.end(&mut s).unwrap_err();
        assert!(
            got.contains(if link {
                "changed while it ran"
            } else {
                "was replaced"
            }),
            "{got}"
        );
        assert!(!away.join("shaders.vk.db.bnge-stamp").exists());
        assert_eq!(before, kept());
        if !link {
            assert_eq!(f.names("user/temp/shaders"), ["shaders.vk.db"]);
            fs::remove_dir_all(&ours).unwrap();
            fs::rename(&away, &ours).unwrap();
        } else {
            back();
        }
    }
}

#[test]
fn a_missing_folder_is_made_and_a_link_is_not_followed() {
    let f = Folder::new();
    assert!(!f.there("user/temp"));
    f.good();
    assert!(f.begin().proven, "a first start can be recorded");
    fs::remove_dir_all(f.path("user/temp")).unwrap();
    fs::create_dir(f.path("else")).unwrap();
    symlink(f.path("else"), f.path("user/temp")).unwrap();
    let s = f.begin();
    assert!(s.why.contains("temp is a link"), "{}", s.why);
    assert!(s.record.is_none() && f.names("else").is_empty());
}

#[test]
fn another_card_is_another_input() {
    let f = Folder::new();
    let none = f.digest();
    // as in /sys/class/drm: the card's own folder, a socket's (its device is the card), a screen without a PCI card
    let card = |n: u32, vendor: &str, device: &str| {
        f.write(&format!("cards/card{n}/device/vendor"), vendor);
        f.write(&format!("cards/card{n}/device/device"), device);
    };
    f.write("cards/card1-DP-1/device/status", "connected");
    f.write("cards/version", "drm 1.1.0");
    f.write("cards/card0/device/modalias", "platform:simple-framebuffer");
    assert_eq!(f.digest(), none, "no card");
    card(1, "0x1002\n", "0x744c\n");
    let one = f.digest();
    assert_ne!(one, none);
    card(2, "0x10de\n", "0x2684\n");
    let two = f.digest();
    assert_ne!(two, one, "a second one");
    // the numbers can change from one boot to the next, the cards stay the same
    card(1, "0x10de\n", "0x2684\n");
    card(2, "0x1002\n", "0x744c\n");
    assert_eq!(f.digest(), two);
    card(1, "0x10de\n", "0x2685\n");
    assert_ne!(f.digest(), two, "another one in its place");
}

#[test]
fn mods_switched_on_late_after_a_game_update() {
    // the game starts with all mods off, the player switches them on while playing: they are loaded once, late. What was
    // built before that came from the stock files.
    let f = Folder::new();
    for (line, off) in [
        ("No need to disable mods: no version update detected", false),
        ("Mods disabled by setting disableModsAfterUpdate", true),
    ] {
        let mut s = f.start(false);
        f.play_with(
            &mut s,
            &format!("2.0|I|GELua.core_modmanager| {line}\n{SHUTDOWN}"),
        );
        f.write_store();
        if off {
            f.refused(s, "all mods switched off", line);
        } else {
            assert_eq!(f.end(&mut s), Ok(()));
        }
    }
}

#[test]
fn a_question_that_breaks_off_goes_on_to_the_caller() {
    let f = Folder::new();
    let db = format!("user/{STORE}");
    f.good();
    let kept = f.text(&db);
    let broken = super::begin(&f.inputs(), || Err("the player stopped the app"), LIMITS);
    assert_eq!(broken.err(), Some("the player stopped the app"));
    assert_eq!(f.text(&db), kept, "nothing was taken away yet");
}

#[test]
fn another_game_is_looked_for_after_the_walk() {
    let f = Folder::new();
    let db = format!("user/{STORE}");
    // begun during the walk
    f.good();
    let kept = f.text(&db);
    let s = begin(&f.inputs(), || false, LIMITS);
    assert!(!s.proven && s.record.is_none());
    assert_eq!(f.text(&db), kept, "that game's");
    // ended during the walk, its store written
    f.good();
    let ended = || {
        std::thread::sleep(Duration::from_millis(20));
        f.write_store();
        true
    };
    let s = begin(&f.inputs(), ended, LIMITS);
    assert!(s.why.contains("shader store changed"), "{}", s.why);
}

/// One session with these looks after the first one, then the end.
fn watched(f: &Folder, looks: &[(bool, &[u32])]) -> Result<(), String> {
    let mut s = f.begin();
    f.look(&mut s, true, looks[0].1);
    f.log(&format!("{}{READY}{SHUTDOWN}", f.title(10)));
    f.write("user/mods/db.json", r#"{"mods":{}}"#);
    f.write_store();
    for (runs, games) in &looks[1..] {
        f.look(&mut s, *runs, games);
    }
    f.finish(&s, Some(0))
}

/// Outside review F1: whose game it is tells only where its process comes from.
#[test]
fn only_games_that_come_from_our_process() {
    let f = Folder::new();
    let (game, other): (&[u32], &[u32]) = (&[GAME], &[OTHER]);
    let foreign = Err("another game ran meanwhile".to_owned());
    // a wrapper runs our game, waits on and gives its code at last
    let review = [(true, game), (true, &[]), (true, other), (true, other)];
    let ends = [(true, &[][..]), (false, &[])];
    assert_eq!(watched(&f, &[&review[..], &ends].concat()), foreign);
    for looks in [
        &[
            (true, &[][..]),
            (true, other),
            (true, &[]),
            (true, game),
            (false, &[]),
        ][..],
        &[
            (true, game),
            (true, &[]),
            (false, &[]),
            (false, other),
            (false, &[]),
        ],
        &[(true, &[GAME, OTHER]), (true, game), (false, &[])],
        &[(true, game), (true, &[GAME, OTHER]), (false, &[])],
        // (from ours no more, once ours has ended)
        &[(true, game), (false, game), (false, &[])],
    ] {
        assert_eq!(watched(&f, looks), foreign, "{looks:?}");
        assert!(!f.begin().proven);
    }
    // the container puts another process in the first one's place, or one splits off
    assert_eq!(
        watched(
            &f,
            &[
                (true, game),
                (true, &[]),
                (true, &[103]),
                (true, &[103, GAME]),
                (true, &[OURS]),
                (false, &[])
            ]
        ),
        Ok(())
    );
    // the same number, another process
    let mut s = f.begin();
    f.play(&mut s);
    f.write_store();
    f.process(GAME, 1);
    f.look(&mut s, true, game);
    f.refused(s, "another game ran", "an id used again");
    assert_eq!(
        watched(&f, &[(true, &[]), (false, &[])]),
        Err("no process of the game was seen".into())
    );
    // the store only counts as it is once ours has ended
    assert_eq!(
        watched(&f, &[(true, game), (true, &[])]),
        Err("the game left no shader store".into())
    );
}

#[test]
fn a_foreign_game_when_the_start_is_known_to_run() {
    let f = Folder::new();
    let db = format!("user/{STORE}");
    for ours in [true, false] {
        f.write(&db, "that game's");
        let mut s = f.begin();
        f.look(&mut s, ours, if ours { &[OTHER, GAME] } else { &[] });
        assert_eq!(f.text(&db), "that game's");
        assert!(f.end(&mut s).is_err());
    }
}

#[test]
fn what_the_parents_are_read_from() {
    let f = Folder::new();
    let proc = f.path("proc");
    let from = |pid| comes_from(&proc, pid, Some(5));
    f.process(5, 4);
    f.process(6, 5);
    assert_eq!((from(5), from(6)), (Some(true), Some(true)));
    assert_eq!(comes_from(&proc, 6, None), Some(false));
    assert_eq!(from(7), None, "gone meanwhile");
    f.process(8, 7);
    assert_eq!(from(8), Some(false), "its parent stays unknown");
    f.process(9, 10);
    f.process(10, 9);
    assert_eq!(from(9), Some(false), "no end");
    f.write("proc/11/stat", "11 (x");
    assert_eq!(from(11), Some(false));
    // the real ones
    let mut child = Command::new("sleep").arg("5").spawn().unwrap();
    let (proc, me) = (Path::new("/proc"), std::process::id());
    assert_eq!(comes_from(proc, child.id(), Some(me)), Some(true));
    assert_eq!(comes_from(proc, me, Some(child.id())), Some(false));
    child.kill().unwrap();
    child.wait().unwrap();
    assert_eq!(comes_from(proc, child.id(), Some(me)), None);
}

#[test]
fn a_hole_in_the_watch() {
    let f = Folder::new();
    for (gap, slow, good) in [(7., 0., true), (9., 0., false), (3., 6., false)] {
        let mut s = f.begin();
        f.play(&mut s);
        f.write_store();
        let r = s.record.as_mut().unwrap();
        let from = r.looked.unwrap() + gap;
        r.look(&Look {
            ours: Some(OURS),
            games: &[GAME],
            seen: true,
            from,
            to: from + slow,
            proc: &f.path("proc"),
        });
        let got = f.end(&mut s);
        assert_eq!(got.is_ok(), good, "{gap} {slow} {got:?}");
        assert!(good || got.unwrap_err().contains("watch all the time"));
    }
}

#[test]
fn a_game_known_only_by_its_connection() {
    let f = Folder::new();
    for (ours, good) in [(Some(OURS), true), (None, false)] {
        let mut s = f.begin();
        f.play(&mut s);
        f.write_store();
        let r = s.record.as_mut().unwrap();
        let from = r.looked.unwrap() + 1.;
        r.look(&Look {
            ours,
            games: &[],
            seen: true,
            from,
            to: from,
            proc: &f.path("proc"),
        });
        assert_eq!(f.end(&mut s).is_ok(), good);
    }
}

#[test]
fn the_stores_place_must_be_plain() {
    let f = Folder::new();
    let (db, stamp) = (format!("user/{STORE}"), format!("user/{STAMP}"));
    f.write("else/shaders/shaders.vk.db", "another profile's");
    f.write("else/shaders/shaders.vk.db.bnge-stamp", "text");
    let put = |p: &str, to: &str| {
        let at = f.path(p);
        let _ = fs::remove_dir_all(&at);
        let _ = fs::remove_file(&at);
        match to {
            "" => fs::create_dir(at).unwrap(),
            "|" => f.pipe(p),
            to => symlink(f.path(to), at).unwrap(),
        }
    };
    let clean = || {
        let at = f.path("user/temp");
        let _ = fs::remove_file(&at);
        let _ = fs::remove_dir_all(&at);
    };
    let same = |case: &str| {
        for (p, text) in [("", "another profile's"), (".bnge-stamp", "text")] {
            assert_eq!(
                f.text(&format!("else/{STORE}{p}").replace("temp/", "")),
                text,
                "{case}"
            );
        }
    };
    for (p, to) in [
        ("user/temp", "else"),
        ("user/temp/shaders", "else/shaders"),
        (&db, "else/shaders/shaders.vk.db"),
        (&stamp, "else/shaders/shaders.vk.db.bnge-stamp"),
        (&db, "nowhere"),
        (&stamp, ""), // (a folder)
        (&stamp, "|"),
        (&db, "|"),
        (&db, ""),
    ] {
        let case = format!("{p} -> {to}");
        clean();
        f.good();
        put(p, to);
        let s = f.begin();
        assert!(!s.proven && s.record.is_none(), "{case}: {}", s.why);
        assert!(s.why.contains("cannot be used"), "{case}: {}", s.why);
        same(&case);
        // it appears while the game runs (a stamp's name: nobody but we should have used it, so it goes)
        for proven in [false, true] {
            clean();
            let mut s = f.start(proven);
            f.play(&mut s);
            f.write_store();
            put(p, to);
            let got = f.end(&mut s);
            assert!(
                got.is_err() || p == stamp && !to.is_empty(),
                "{case}: {got:?}"
            );
            same(&case);
        }
    }
    clean();
    symlink(f.path("else"), f.path("user/temp")).unwrap();
    assert!(forget(&f.path("user")).is_err());
    same("forget");
    clean();
    forget(&f.path("user")).unwrap();
    assert!(!f.there("user/temp"), "nothing to forget, nothing made");
}

#[test]
fn the_stamp_is_never_written_through_a_link() {
    let f = Folder::new();
    let stamp = format!("user/{STAMP}");
    f.write("document", "mine");
    // (waiting where the stamp is made)
    let tmp = f.path(&format!("{stamp}.bnge-tmp"));
    let mut s = f.start(false);
    f.play(&mut s);
    f.write_store();
    symlink(f.path("document"), &tmp).unwrap();
    f.end(&mut s).unwrap();
    assert_eq!(f.text("document"), "mine");
    assert!(!fs::symlink_metadata(f.path(&stamp)).unwrap().is_symlink());
    assert!(f.begin().proven);
}

#[test]
fn a_store_changed_after_the_last_look() {
    let f = Folder::new();
    let db = format!("user/{STORE}");
    let mut s = f.start(false);
    f.play(&mut s);
    f.write_store();
    f.look(&mut s, false, &[]);
    std::thread::sleep(Duration::from_millis(20));
    f.write_store();
    let got = f.finish(&s, Some(0)).unwrap_err();
    assert!(got.contains("changed after the game had ended"), "{got}");
    assert!(!f.begin().proven);
    // the last look counts, and what comes after the stamp shows at the next start
    let mut s = f.start(false);
    f.play(&mut s);
    f.look(&mut s, false, &[]);
    f.write_store();
    f.end(&mut s).unwrap();
    std::thread::sleep(Duration::from_millis(20));
    let file = File::options().write(true).open(f.path(&db)).unwrap();
    file.write_all_at(b"B", 0).unwrap();
    let s = f.begin();
    assert!(s.why.contains("shader store changed"), "{}", s.why);
}

#[test]
fn a_store_with_the_same_size_and_time_but_other_bytes() {
    let f = Folder::new();
    let db = f.path("user").join(STORE);
    f.good();
    let old = fs::metadata(&db).unwrap();
    std::thread::sleep(Duration::from_millis(20));
    let other = "x".repeat(old.len() as usize);
    fs::write(&db, other).unwrap();
    let file = File::open(&db).unwrap();
    file.set_modified(old.modified().unwrap()).unwrap();
    let new = fs::metadata(&db).unwrap();
    assert_eq!(
        (old.len(), old.modified().unwrap()),
        (new.len(), new.modified().unwrap())
    );
    let s = f.begin();
    assert!(s.why.contains("shader store changed"), "{}", s.why);
}

#[test]
fn the_log_must_be_this_sessions_and_end_with_the_shutdown() {
    let f = Folder::new();
    let second = |f: &Folder| f.title(10);
    let far = "50.0|D|x| a line of the game\n".repeat(100_000); // (2.6 MB: longer than any log kept so far)
    for proven in [false, true] {
        let try_it = |case: &str, why: &str, play: &dyn Fn(&mut Start)| {
            let mut s = f.start(proven);
            play(&mut s);
            f.write_store();
            f.refused(s, why, case);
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
        try_it("a second start line", other, &|s| {
            f.play_with(s, &format!("{}{SHUTDOWN}", second(&f)));
        });
        try_it("... only near the end of a long log", other, &|s| {
            f.play_with(s, &format!("{far}{}{SHUTDOWN}", second(&f)));
        });
        try_it("... only near the start of a long log", other, &|s| {
            f.play_with(s, &format!("{}{far}{SHUTDOWN}", second(&f)));
        });
        try_it("... in the middle of a long log", other, &|s| {
            f.play_with(s, &format!("{far}{}{far}{SHUTDOWN}", second(&f)));
        });
        try_it(
            "the mods loaded again there",
            "loaded its mods again",
            &|s| {
                f.play_with(s, &format!("{far}{READY}{far}{SHUTDOWN}"));
            },
        );
        try_it("a log without end", "too large", &|s| {
            f.play(s);
            let log = File::options().append(true).open(f.path("user/beamng.log"));
            log.unwrap().set_len(LOG_MAX + 1).unwrap();
        });
        try_it("a whole second session after ours", other, &|s| {
            f.play(s);
            f.log(&format!("{}{READY}{SHUTDOWN}", f.title(10)));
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
        let mut s = f.begin();
        f.look(&mut s, true, &[GAME]);
        f.write_store();
        f.refused(s, "no log of its own", "the log is the last session's");
        // no log at all
        let mut s = f.start(proven);
        f.look(&mut s, true, &[GAME]);
        fs::remove_file(f.path("user/beamng.log")).unwrap();
        f.write_store();
        f.refused(s, "cannot be read", "no log at all");
        // a long session is no worse than a short one
        let mut s = f.start(proven);
        f.play_with(&mut s, &format!("{far}{SHUTDOWN}"));
        f.write_store();
        f.end(&mut s).unwrap();
    }
}

#[test]
fn mods_that_moved_during_the_session() {
    let f = Folder::new();
    let why = "a mod was switched, added or removed";
    for proven in [false, true] {
        let mut s = f.start(proven);
        f.play(&mut s);
        f.write("user/mods/unpacked/own/shaders/own/p.hlsl", "swapped");
        f.write_store();
        f.refused(s, "a mod changed while it ran", "our shader swapped");

        let mut s = f.start(proven);
        f.look(&mut s, true, &[GAME]);
        // the list was last written 90 s after the mods' start-up, its time set back by a tool
        f.log(&format!("{}{READY}{SHUTDOWN}", f.title(100)));
        f.write("user/mods/db.json", r#"{"mods":{}}"#);
        f.set_modified("user/mods/db.json", now() - 90);
        f.set_modified("user/mods", now() - 5000);
        f.write_store();
        f.refused(s, why, "the list written later");

        let mut s = f.start(proven);
        f.play(&mut s);
        std::thread::sleep(Duration::from_millis(1100));
        f.write("user/mods/dropped.zip", "x");
        fs::remove_file(f.path("user/mods/dropped.zip")).unwrap();
        f.set_modified("user/mods", now() - 5000); // (as rsync or tar leave it)
        f.write_store();
        f.refused(s, why, "put in and taken out, the folder's time set back");
    }
}

#[test]
fn how_the_process_ended() {
    let f = Folder::new();
    for (code, why) in [(Some(1), "ended with code 1"), (None, "not known")] {
        let mut s = f.start(false);
        f.play(&mut s);
        f.write_store();
        f.look(&mut s, false, &[]);
        let got = f.finish(&s, code).unwrap_err();
        assert!(got.contains(why), "{got}");
        assert!(!f.begin().proven);
    }
    f.good();
    let s = begin(&f.inputs(), || false, LIMITS);
    assert!(
        !s.proven && s.record.is_none(),
        "another game runs before the start"
    );
    assert!(!f.begin().proven, "and the stamp is gone");
}
