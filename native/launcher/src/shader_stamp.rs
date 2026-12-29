//! May the native Linux game load its store of translated shaders (temp/shaders/shaders.vk.db) at this start?
//!
//! The game keys that store by shader path, stage and macros, not by the shader's text, so a changed shader file can
//! be served from an old build. The launcher therefore passes -noLoadShaderCache, which costs a slow start. This
//! module proves the one case where that is not needed: nothing that feeds the store changed since a start that
//! ended well and wrote it. Every doubt and every error ends in "pass the flag".
//!
//! Who wrote the store is never argued from file times: before a start with the flag the old store is taken away
//! (begin), so a store that is there after the session was written in it; a start without the flag began with a store
//! proven good. (One time is looked at, only to refuse: a store older than the game's own start.) What is left to show
//! at the end is that the game's files, the mods and the game itself were the same all through the session.
use sha2::{Digest, Sha256};
use std::ffi::OsStr;
use std::fmt::Write as _;
use std::fs::{self, File, FileType, Metadata};
use std::io::{self, BufRead, BufReader, Read, Write as _};
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, Instant};

pub const FORMAT: &str = "bnge-shader-stamp 2";
pub const STORE: &str = "temp/shaders/shaders.vk.db";
pub const STAMP: &str = "temp/shaders/shaders.vk.db.bnge-stamp";
/// The store of before a start with the flag, until that start is known to run (started).
const ASIDE: &str = "temp/shaders/shaders.vk.db.bnge-aside";
/// (Linux; elsewhere there is no such folder, and no native Linux game)
pub const CARDS: &str = "/sys/class/drm";
const LOG: &str = "beamng.log";
const PREVIOUS_LOG: &str = "beamng.1.log";

/// Folders of the game with many files and, as shipped, no shaders (0.40.6: 13,000 of 14,500): only a file with a
/// shader's ending counts there.
const GAME_NAMES_ONLY: [&str; 5] = ["campaigns", "gameplay", "lua", "locales", "ui"];
/// In the user folder: walked on their own.
const USER_SKIP: [&str; 2] = ["mods", "shaders"];
const SHADER_ENDINGS: [&str; 14] = [
    "hlsl", "hlsli", "glsl", "glslinc", "fx", "fxh", "cginc", "h", "inc", "vert", "frag", "comp",
    "spv", "link",
];
const DEPTH: usize = 40;
const SECOND: i128 = 1_000_000_000;
/// No file read whole is near this (our shaders, the sky files, the mod lists and settings seen so far: some kB).
const BYTES_MAX: u64 = 16 << 20;
const STAMP_MAX: u64 = 4096;
/// The game's log: 0.1 to 1.1 MB in the sessions kept so far; a long one full of errors must fit too.
const LOG_MAX: u64 = 64 << 20;
/// A file is read in pieces of this size, the time looked at after each.
const PIECE: u64 = 1 << 20;
/// The game writes mods/db.json at the end of its mod start-up; 0 to 1 s after the log line in 34 kept sessions.
const MOD_WRITE_S: f64 = 5.;

/// What one start gives the game, and where its files are.
pub struct Inputs {
    pub game: PathBuf,
    pub user: PathBuf,
    /// Our own mod's folder name in mods/unpacked.
    pub own_mod: String,
    /// The game's files the sky patch changes, relative to the game folder.
    pub patched: Vec<String>,
    /// The command line without the flag.
    pub words: Vec<Vec<u8>>,
    /// Libraries preloaded into the game.
    pub libs: Vec<PathBuf>,
    /// Where the system lists its graphics cards (CARDS).
    pub cards: PathBuf,
}

#[derive(Clone, Copy)]
pub struct Limits {
    pub files: usize,
    pub time: Duration,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct State {
    size: u64,
    modified: i128,
    changed: i128,
}

/// What was true just before the game was started.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Before {
    digest: [u8; 32],
    log: Option<String>,
    previous_log: Option<String>,
    /// The start has the flag, so no store was there.
    empty: bool,
}

pub struct Start {
    pub proven: bool,
    pub why: String,
    /// An old store lies set aside: started must be told how the start went.
    pub aside: bool,
    pub before: Option<Before>,
}

fn other(text: impl Into<String>) -> io::Error {
    io::Error::other(text.into())
}

#[cfg(unix)]
fn times(m: &Metadata) -> io::Result<(i128, i128)> {
    use std::os::unix::fs::MetadataExt;
    let ns = |s: i64, n: i64| i128::from(s) * SECOND + i128::from(n);
    Ok((ns(m.mtime(), m.mtime_nsec()), ns(m.ctime(), m.ctime_nsec())))
}

// Only the native Linux start asks; this keeps the shared module building on Windows.
#[cfg(not(unix))]
fn times(m: &Metadata) -> io::Result<(i128, i128)> {
    let ns = m
        .modified()?
        .duration_since(std::time::UNIX_EPOCH)
        .map_err(io::Error::other)?
        .as_nanos() as i128;
    Ok((ns, ns))
}

#[cfg(unix)]
pub fn raw(s: &OsStr) -> Vec<u8> {
    use std::os::unix::ffi::OsStrExt;
    s.as_bytes().to_vec()
}

#[cfg(not(unix))]
pub fn raw(s: &OsStr) -> Vec<u8> {
    s.to_string_lossy().into_owned().into_bytes()
}

/// The path a word of the command line names (raw's other way).
fn path(word: &[u8]) -> PathBuf {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        OsStr::from_bytes(word).into()
    }
    #[cfg(not(unix))]
    {
        String::from_utf8_lossy(word).into_owned().into()
    }
}

fn state(m: &Metadata) -> io::Result<State> {
    let (modified, changed) = times(m)?;
    #[cfg(all(test, unix))]
    let (modified, changed) = if tests::NO_TIMES.get() {
        (0, 0)
    } else {
        (modified, changed)
    };
    Ok(State {
        size: m.len(),
        modified,
        changed,
    })
}

/// None: not there. Anything else that keeps it from being read is an error.
fn known(path: &Path) -> io::Result<Option<Metadata>> {
    match fs::metadata(path) {
        Ok(m) => Ok(Some(m)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

/// The same for the entry itself, a link not followed.
fn entry_itself(path: &Path) -> io::Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(m) => Ok(Some(m)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

/// The store's folders and files must be the user folder's own, plain ones: through a link another profile's game could
/// write the store, and we would remove or write files somewhere else.
fn plain_places(user: &Path) -> io::Result<()> {
    for (rel, folder) in [
        ("temp", true),
        ("temp/shaders", true),
        (STORE, false),
        (STAMP, false),
        (ASIDE, false),
    ] {
        match entry_itself(&user.join(rel))? {
            Some(m) if folder && !m.is_dir() => {
                return Err(other(format!("{rel} is a link or no folder")))
            }
            Some(m) if !folder && !m.is_file() => {
                return Err(other(format!("{rel} is a link or no plain file")))
            }
            _ => (),
        }
    }
    Ok(())
}

/// The store as it is, None when it is missing or empty.
fn store(user: &Path) -> io::Result<Option<State>> {
    match entry_itself(&user.join(STORE))? {
        Some(m) if m.is_file() && m.len() > 0 => state(&m).map(Some),
        _ => Ok(None),
    }
}

/// Opened without waiting (a pipe nobody writes to would block for ever), and surely a file on a disk.
fn open_plain(path: &Path) -> io::Result<File> {
    let mut how = fs::OpenOptions::new();
    how.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        // O_NONBLOCK (x86-64 and ARM Linux; the BSDs and macOS)
        how.custom_flags(if cfg!(target_os = "linux") {
            0o4000
        } else {
            0x4
        });
    }
    let f = how.open(path)?;
    if !f.metadata()?.is_file() {
        return Err(other(format!("{} is no plain file", path.display())));
    }
    Ok(f)
}

fn in_time(until: Instant) -> io::Result<()> {
    if Instant::now() > until {
        return Err(other("too slow"));
    }
    Ok(())
}

/// A whole small file.
fn read_plain(path: &Path, max: u64, until: Instant) -> io::Result<Vec<u8>> {
    let mut out = Vec::new();
    let mut f = open_plain(path)?.take(max + 1);
    while f.by_ref().take(PIECE).read_to_end(&mut out)? > 0 {
        in_time(until)?;
    }
    if out.len() as u64 > max {
        return Err(other(format!("{} is too large", path.display())));
    }
    Ok(out)
}

/// What was done to a file; false: it was not there.
fn was_there(done: io::Result<()>) -> io::Result<bool> {
    match done {
        Ok(()) => Ok(true),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e),
    }
}

/// A link's way must not go over a further link: that one could point elsewhere for a while and back, and nothing the
/// walk looks at would show it. base: the link's own folder, without links.
fn straight(base: &Path, target: &Path) -> io::Result<()> {
    let mut at = base.to_path_buf();
    for c in target.components() {
        match c {
            Component::ParentDir => {
                at.pop();
            }
            Component::Normal(name) => {
                at.push(name);
                match entry_itself(&at)? {
                    Some(m) if m.file_type().is_symlink() => {
                        return Err(other(format!(
                            "a link over a further link, {}",
                            at.display()
                        )))
                    }
                    Some(_) => (),
                    None => return Ok(()), // (a link to nothing)
                }
            }
            Component::CurDir => (),
            Component::RootDir | Component::Prefix(_) => at.push(c),
        }
    }
    Ok(())
}

fn shader_file(name: &OsStr) -> bool {
    Path::new(name).extension().is_some_and(|e| {
        let e = e.to_string_lossy();
        SHADER_ENDINGS.iter().any(|s| e.eq_ignore_ascii_case(s))
    })
}

#[derive(Clone, Copy, PartialEq)]
enum Take {
    /// Every file, and the folders' own times.
    Everything,
    /// Every file with its bytes, and the folders' own times.
    Bytes,
    /// Only files with a shader's ending; the bytes too when set.
    Shaders { bytes: bool },
}

struct Walk {
    hash: Sha256,
    left: usize,
    until: Instant,
}

impl Walk {
    fn new(limits: Limits) -> Self {
        Self {
            hash: Sha256::new(),
            left: limits.files,
            until: Instant::now() + limits.time,
        }
    }

    /// Length-framed, so no two different lists give the same bytes.
    fn item(&mut self, parts: &[&[u8]]) {
        self.hash.update((parts.len() as u64).to_le_bytes());
        for p in parts {
            self.hash.update((p.len() as u64).to_le_bytes());
            self.hash.update(p);
        }
    }

    fn count(&mut self) -> io::Result<()> {
        self.left = self
            .left
            .checked_sub(1)
            .ok_or_else(|| other("too many files"))?;
        in_time(self.until)
    }

    fn stat(&mut self, tag: &[u8], rel: &[u8], m: &Metadata) -> io::Result<()> {
        let s = state(m)?;
        // (a folder's size is the file system's own affair)
        let size = if m.is_dir() { 0 } else { s.size };
        self.item(&[
            tag,
            rel,
            &size.to_le_bytes(),
            &s.modified.to_le_bytes(),
            &s.changed.to_le_bytes(),
        ]);
        Ok(())
    }

    /// The entry itself when it is a link: where it points, and its own times (they show one swapped and put back).
    fn link(&mut self, path: &Path, rel: &[u8]) -> io::Result<()> {
        let m = fs::symlink_metadata(path)?;
        if m.file_type().is_symlink() {
            let target = fs::read_link(path)?;
            straight(&fs::canonicalize(path.parent().unwrap_or(path))?, &target)?;
            self.item(&[b"link", rel, &raw(target.as_os_str())]);
            self.stat(b"link", rel, &m)?;
        }
        Ok(())
    }

    fn file(&mut self, path: &Path, rel: &[u8], m: &Metadata, bytes: bool) -> io::Result<()> {
        if !m.is_file() {
            return Err(other(format!("{} is no plain file", path.display())));
        }
        self.stat(b"file", rel, m)?;
        if bytes {
            let text = read_plain(path, BYTES_MAX, self.until)?;
            self.item(&[b"bytes", &text]);
        }
        Ok(())
    }

    /// One entry of a folder, links followed (their target's name counts too).
    fn entry(
        &mut self,
        path: &Path,
        rel: &[u8],
        kind: FileType,
        take: Take,
        depth: usize,
    ) -> io::Result<()> {
        in_time(self.until)?;
        if depth > DEPTH {
            return Err(other("folders too deep"));
        }
        let everything = !matches!(take, Take::Shaders { .. });
        let named = path.file_name().is_some_and(shader_file);
        if kind.is_file() && !everything && !named {
            return Ok(()); // (most of a user folder: not even looked at)
        }
        let meta = known(path)?;
        let dir = meta.as_ref().is_some_and(Metadata::is_dir);
        if kind.is_symlink() && (everything || named || dir) {
            self.link(path, rel)?;
        }
        let Some(meta) = meta else {
            return Ok(()); // (a link to nothing: its name and target are in)
        };
        if dir {
            if everything {
                self.stat(b"dir", rel, &meta)?;
            }
            return self.folder(path, rel, take, depth + 1, &[]);
        }
        match take {
            Take::Everything => self.file(path, rel, &meta, false),
            Take::Bytes => self.file(path, rel, &meta, true),
            Take::Shaders { bytes } if named => self.file(path, rel, &meta, bytes),
            Take::Shaders { .. } => Ok(()),
        }
    }

    /// A folder's entries in the order of their names' bytes, without those in skip.
    fn folder(
        &mut self,
        path: &Path,
        rel: &[u8],
        take: Take,
        depth: usize,
        skip: &[&str],
    ) -> io::Result<()> {
        let mut names = Vec::new();
        for e in fs::read_dir(path)? {
            self.count()?; // (here, not after the whole list is in memory)
            let e = e?;
            let name = e.file_name();
            if !skip.iter().any(|s| OsStr::new(s) == name) {
                names.push((raw(&name), name, e.file_type()?));
            }
        }
        names.sort_by(|a, b| a.0.cmp(&b.0));
        for (bytes, name, kind) in names {
            let mut inner = rel.to_vec();
            inner.push(b'/');
            inner.extend(bytes);
            self.entry(&path.join(name), &inner, kind, take, depth)?;
        }
        Ok(())
    }

    /// A folder that may not be there.
    fn root(&mut self, path: &Path, rel: &[u8], take: Take) -> io::Result<()> {
        match fs::symlink_metadata(path) {
            Ok(m) => self.entry(path, rel, m.file_type(), take, 0),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                self.item(&[b"absent", rel]);
                Ok(())
            }
            Err(e) => Err(e),
        }
    }
}

fn json(path: &Path, until: Instant) -> io::Result<Option<serde_json::Value>> {
    match read_plain(path, BYTES_MAX, until) {
        Ok(b) => serde_json::from_slice(&b)
            .map(Some)
            .map_err(io::Error::other),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

/// The mods the player (or BeamMP) switched off: the game mounts every other one. The rest of the list is made from
/// the files themselves, at each start.
fn mods_off(user: &Path, until: Instant) -> io::Result<Vec<String>> {
    let Some(list) = json(&user.join("mods/db.json"), until)? else {
        return Ok(vec![]);
    };
    let unclear = || other("mods/db.json not understood");
    let mods = match list.as_object().ok_or_else(unclear)?.get("mods") {
        None => return Ok(vec![]),
        // (an empty Lua table is written as a list)
        Some(serde_json::Value::Array(a)) if a.is_empty() => return Ok(vec![]),
        Some(m) => m.as_object().ok_or_else(unclear)?,
    };
    let mut off: Vec<String> = mods
        .iter()
        .filter(|(_, m)| m.get("active") == Some(&serde_json::Value::Bool(false)))
        .map(|(name, _)| name.clone())
        .collect();
    off.sort();
    Ok(off)
}

/// The game's "all mods off after an update", which db.json does not show.
fn all_mods_off(user: &Path, until: Instant) -> io::Result<bool> {
    let settings = json(&user.join("settings/settings.json"), until)?;
    Ok(settings
        .is_some_and(|s| s.get("disableModsAfterUpdate") == Some(&serde_json::Value::Bool(true))))
}

/// The graphics cards, "vendor device" each, in no order of the system's (their numbers can change at a boot). The store
/// should hold nothing of the card or its driver (two AMD cards compared: the same words); other makers' cards were
/// not compared, and this costs next to nothing.
fn cards(folder: &Path, until: Instant) -> io::Result<Vec<Vec<u8>>> {
    let mut all = Vec::new();
    let list = match fs::read_dir(folder) {
        Ok(list) => list,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(all),
        Err(e) => return Err(e),
    };
    for entry in list {
        let entry = entry?;
        let name = raw(&entry.file_name());
        // ("card1"; "card1-DP-1" is one of its sockets)
        if !name
            .strip_prefix(b"card")
            .is_some_and(|n| !n.is_empty() && n.iter().all(u8::is_ascii_digit))
        {
            continue;
        }
        let id = |what| read_plain(&entry.path().join("device").join(what), 64, until);
        match id("vendor").and_then(|v| Ok([v, id("device")?].concat())) {
            Ok(card) => all.push(card),
            Err(e) if e.kind() == io::ErrorKind::NotFound => (), // (no PCI card: a boot screen, a virtual one)
            Err(e) => return Err(e),
        }
    }
    all.sort();
    all.dedup();
    Ok(all)
}

/// The game uses the folder "current" in its -userpath, whatever the launcher takes for its user folder (one of an older
/// game version, a folder of the player's own, a -userpath in Steam's launch options). It must be the folder looked at.
fn game_uses(i: &Inputs) -> io::Result<Vec<PathBuf>> {
    let user = fs::canonicalize(&i.user)?;
    let mut all = Vec::new();
    let mut words = i.words.iter();
    while let Some(word) = words.next() {
        if !word
            .get(..9)
            .is_some_and(|w| w.eq_ignore_ascii_case(b"-userpath"))
        {
            continue;
        }
        let path = words.next().map(|p| path(p)).filter(|p| p.is_absolute());
        let used = match path {
            Some(p) if word.len() == 9 => p.join("current"),
            _ => return Err(other("the game's -userpath is not understood")),
        };
        if known(&used)?.is_none() || fs::canonicalize(&used)? != user {
            return Err(other(format!(
                "the game uses another user folder, {}",
                used.display()
            )));
        }
        all.push(used);
    }
    if all.is_empty() {
        return Err(other("which user folder the game uses is not known"));
    }
    Ok(all)
}

/// One digest of everything that feeds the store.
pub fn digest(i: &Inputs, limits: Limits) -> io::Result<[u8; 32]> {
    let mut w = Walk::new(limits);
    w.item(&[FORMAT.as_bytes()]);
    let user = fs::canonicalize(&i.user)?;
    for p in [&fs::canonicalize(&i.game)?, &user] {
        w.item(&[b"folder", &raw(p.as_os_str())]);
    }
    w.link(&i.game, b"game")?;
    for used in game_uses(i)? {
        w.link(&used, b"current")?;
    }
    for word in &i.words {
        w.item(&[b"word", word]);
    }
    for lib in &i.libs {
        let name = raw(lib.as_os_str());
        match known(lib)? {
            Some(m) => w.file(lib, &name, &m, false)?,
            None => w.item(&[b"absent", &name]),
        }
    }
    for card in cards(&i.cards, w.until)? {
        w.item(&[b"card", &card]);
    }
    w.folder(&i.game, b"game", Take::Everything, 0, &GAME_NAMES_ONLY)?;
    let names = Take::Shaders { bytes: false };
    for name in GAME_NAMES_ONLY {
        w.root(&i.game.join(name), format!("game/{name}").as_bytes(), names)?;
    }
    for rel in &i.patched {
        match read_plain(&i.game.join(rel), BYTES_MAX, w.until) {
            Ok(text) => w.item(&[b"patched", rel.as_bytes(), &text]),
            Err(e) if e.kind() == io::ErrorKind::NotFound => w.item(&[b"absent", rel.as_bytes()]),
            Err(e) => return Err(e),
        }
    }
    w.root(&i.user.join("shaders"), b"user/shaders", Take::Everything)?;
    // (temp too: the stores themselves and our world's tiles have no shader's ending)
    w.folder(&i.user, b"user", names, 0, &USER_SKIP)?;
    let mods = i.user.join("mods");
    if known(&mods)?.is_some() {
        w.link(&mods, b"mods")?;
        // (its own time is the game's: it writes db.json there at every start, see mods_quiet)
        w.folder(
            &mods,
            b"mods",
            Take::Everything,
            0,
            &["db.json", "unpacked"],
        )?;
        let unpacked = mods.join("unpacked");
        if let Some(m) = known(&unpacked)? {
            w.link(&unpacked, b"mods/unpacked")?;
            w.stat(b"dir", b"mods/unpacked", &m)?;
            w.folder(
                &unpacked,
                b"mods/unpacked",
                Take::Everything,
                1,
                &[i.own_mod.as_str()],
            )?;
            let own = unpacked.join(&i.own_mod);
            w.root(&own.join("shaders"), b"own/shaders", Take::Bytes)?;
            w.root(&own, b"own", Take::Shaders { bytes: true })?;
        }
    }
    for name in mods_off(&i.user, w.until)? {
        w.item(&[b"off", name.as_bytes()]);
    }
    let all_off = all_mods_off(&i.user, w.until)?;
    w.item(&[b"all off", &[u8::from(all_off)]]);
    Ok(w.hash.finalize().into())
}

/// The stamp's whole text. A stamp is believed only when it is exactly this.
fn stamp_text(digest: &[u8; 32], s: &State) -> String {
    let mut out = format!("{FORMAT}\ninputs ");
    for b in digest {
        let _ = write!(out, "{b:02x}");
    }
    let _ = write!(
        out,
        "\nstore {} {} {}\nend\n",
        s.size, s.modified, s.changed
    );
    out
}

/// A log's first line: it names the start's time and the game's build.
fn header(path: &Path) -> io::Result<Option<String>> {
    let mut out = Vec::new();
    match open_plain(path).and_then(|f| f.take(512).read_to_end(&mut out)) {
        Ok(_) => Ok(Some(
            String::from_utf8_lossy(&out)
                .lines()
                .next()
                .unwrap_or_default()
                .to_owned(),
        )),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

/// Take the stamp away for good: a start that ends in any other way than well leaves none behind.
pub fn forget(user: &Path) -> io::Result<()> {
    plain_places(user)?;
    was_there(fs::remove_file(user.join(STAMP))).map(drop)
}

/// Some seconds after the spawn, for a start whose begin said aside. runs: the game is there, so the store of before is
/// not needed any more. Not: the start failed, and the game started by Steam instead finds its store as if we had not
/// been here. False: no store lay aside any more. Another start gave it back, so one that is there is not surely ours.
/// (That a store is there already says nothing: the game writes it as soon as a level is loaded.)
pub fn started(user: &Path, runs: bool) -> io::Result<bool> {
    plain_places(user)?;
    let (store, aside) = (user.join(STORE), user.join(ASIDE));
    was_there(if !runs && entry_itself(&store)?.is_none() {
        fs::rename(&aside, &store)
    } else {
        fs::remove_file(&aside)
    })
}

/// Just before the spawn: is the store proven, and what the end is compared with. alone: no other game runs now. Its
/// error is no answer but the caller's own (the player stopped the app): it goes on, with the old store still in place.
/// Not proven (the flag is passed: the game would not read the store): the old store is taken away. A start that could
/// not do that, or not check everything, has nothing to be compared with, so its end records nothing.
pub fn begin<E>(
    i: &Inputs,
    alone: impl FnOnce() -> Result<bool, E>,
    limits: Limits,
) -> Result<Start, E> {
    let flag = |why: String| Start {
        proven: false,
        why,
        aside: false,
        before: None,
    };
    // (first of all: nothing is touched in a folder the game does not use)
    if let Err(e) = plain_places(&i.user).and_then(|()| game_uses(i)) {
        return Ok(flag(format!(
            "the shader store's place cannot be used ({e})"
        )));
    }
    let stamp = read_plain(&i.user.join(STAMP), STAMP_MAX, Instant::now() + limits.time);
    if let Err(e) = forget(&i.user) {
        return Ok(flag(format!(
            "the last start's record cannot be removed ({e})"
        )));
    }
    let digest = digest(i, limits);
    // (after the walk, which can take seconds, and before the store is looked at: a game begun meanwhile is seen, and what
    // one that ended meanwhile wrote shows as a change)
    if !alone()? {
        return Ok(flag("another game seems to be running".into()));
    }
    let look = || -> io::Result<_> {
        let before = Before {
            digest: digest?,
            log: header(&i.user.join(LOG))?,
            previous_log: header(&i.user.join(PREVIOUS_LOG))?,
            empty: true,
        };
        Ok((store(&i.user)?, before))
    };
    let (why, before) = match look() {
        Err(e) => (Some(format!("not everything could be checked ({e})")), None),
        Ok((store, before)) => {
            let why = match (&stamp, &store) {
                (Err(_), _) => Some("no earlier start that ended well is on record"),
                (_, None) => Some("the game's shader store is not there"),
                (Ok(text), Some(s)) => difference(text, &stamp_text(&before.digest, s)),
            };
            (why.map(str::to_owned), Some(before))
        }
    };
    let Some(why) = why else {
        return Ok(Start {
            proven: true,
            why: "nothing that feeds the game's shader store changed since the last start that ended well".into(),
            aside: false,
            before: before.map(|b| Before { empty: false, ..b }),
        });
    };
    // (one left there by a launcher that was ended stays until there is a newer one: this start may still give it back)
    let (store, aside) = (i.user.join(STORE), i.user.join(ASIDE));
    Ok(
        match was_there(fs::rename(&store, &aside)).and_then(|_| entry_itself(&aside)) {
            Err(e) => flag(format!("{why}; the old store cannot be removed ({e})")),
            Ok(old) => Start {
                proven: false,
                why,
                aside: old.is_some(),
                before,
            },
        },
    )
}

/// None: the stamp is exactly what would be written now. Else what differs, for the player.
fn difference(stamp: &[u8], now: &str) -> Option<&'static str> {
    if stamp == now.as_bytes() {
        return None;
    }
    let old = String::from_utf8_lossy(stamp);
    let same = |n: usize| old.lines().nth(n) == now.lines().nth(n);
    Some(if !same(0) || !same(3) {
        "the last start's record is not readable"
    } else if !same(1) {
        "the game, a mod or a start option changed since the last start that ended well"
    } else {
        "the game's shader store changed since the last start that ended well"
    })
}

/// Seconds since 1970 of "2026-12-29 07:29:49 -0500".
fn stamp_time(text: &str) -> Option<i64> {
    let mut parts = text.split_ascii_whitespace();
    let mut numbers = |sep: char| -> Option<[i64; 3]> {
        let mut n = parts.next()?.split(sep).map(|x| x.parse::<i64>().ok());
        let out = [n.next()??, n.next()??, n.next()??];
        n.next().is_none().then_some(out)
    };
    let [year, month, day] = numbers('-')?;
    let [hour, minute, second] = numbers(':')?;
    let zone = parts.next()?;
    let (sign, digits) = match zone.split_at_checked(1)? {
        ("-", d) => (-1, d),
        ("+", d) => (1, d),
        _ => return None,
    };
    if digits.len() != 4
        || !digits.bytes().all(|b| b.is_ascii_digit())
        || !(1..=12).contains(&month)
    {
        return None;
    }
    let offset =
        sign * (digits[..2].parse::<i64>().ok()? * 60 + digits[2..].parse::<i64>().ok()?) * 60;
    // Days from the civil date (Howard Hinnant's algorithm).
    let y = if month <= 2 { year - 1 } else { year };
    let era = y.div_euclid(400);
    let yoe = y.rem_euclid(400);
    let doy = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let days = era * 146_097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719_468;
    Some(days * 86_400 + hour * 3600 + minute * 60 + second - offset)
}

fn seconds(line: &str) -> Option<f64> {
    line.split('|').next()?.trim().parse().ok()
}

/// The session's own log, read to its end: one start, ours, ended by the game itself. Gives (start in s since 1970,
/// s from there to the game's mod start-up).
fn session(user: &Path, before: &Before) -> Result<(i64, f64), String> {
    const STARTED: &str = "Log started - ";
    let path = user.join(LOG);
    let unread = |e: io::Error| format!("the game's log cannot be read ({e})");
    let f = open_plain(&path).map_err(unread)?;
    if f.metadata().map_err(unread)?.len() > LOG_MAX {
        return Err("the game's log is too large to be checked".into());
    }
    let mut log = BufReader::with_capacity(1 << 16, f.take(LOG_MAX));
    let (mut title, mut end) = (String::new(), String::new());
    let (mut starts, mut ready, mut line) = (0, Vec::new(), Vec::new());
    let mut all_off = false;
    for n in 0.. {
        line.clear();
        if log.read_until(b'\n', &mut line).map_err(unread)? == 0 {
            break;
        }
        let text = String::from_utf8_lossy(&line);
        starts += u32::from(text.contains(STARTED));
        all_off |= text.contains("Mods disabled by setting disableModsAfterUpdate");
        if text.contains("initDB|") && text.contains("Notification") && text.contains("to callback")
        {
            ready.push(seconds(&text));
        }
        if n == 0 {
            title = text.trim_end().to_owned();
        }
        if !text.trim().is_empty() {
            end.clear();
            end.push_str(&text);
        }
    }
    let now = header(&path).map_err(unread)?;
    if now == before.log || !title.contains(STARTED) {
        return Err("the game wrote no log of its own in this user folder".into());
    }
    let previous = header(&user.join(PREVIOUS_LOG)).map_err(unread)?;
    let expected = if before.log.is_some() {
        &before.log
    } else {
        &before.previous_log
    };
    if &previous != expected || starts != 1 {
        return Err("another game was started meanwhile".into());
    }
    if !end.contains("|shutdown| This part of shutdown procedure took") {
        return Err("the game's log does not end with its own shutdown".into());
    }
    // (after a game update; switched on in the game they are loaded late, after shaders were built without them)
    if all_off {
        return Err("the game started with all mods switched off".into());
    }
    let start = title
        .rsplit(" - ")
        .find_map(|p| stamp_time(p.trim_end_matches(['-', ' '])))
        .ok_or("the start's time in the game's log is not understood")?;
    match ready[..] {
        [Some(s)] => Ok((start, s)),
        [] | [None] => Err("the game's log does not show its mods being loaded".into()),
        _ => Err("the game loaded its mods again while it ran".into()),
    }
}

/// The game writes mods/db.json once when its mods are loaded, then again whenever one is switched, added or removed.
/// Written only then, and nothing in the mods folder itself changed later: the same mods all session. By the change time:
/// a tool that puts files in can set the other one back (rsync, tar).
fn mods_quiet(user: &Path, start: i64, ready: f64) -> Result<(), String> {
    let time = |p: &str| -> io::Result<f64> {
        let m = fs::metadata(user.join(p))?;
        Ok((state(&m)?.changed - i128::from(start) * SECOND) as f64 / SECOND as f64)
    };
    let read = |p: &str| time(p).map_err(|e| format!("{p} cannot be checked ({e})"));
    let (list, folder) = (read("mods/db.json")?, read("mods")?);
    // (the log's start time has no fraction)
    if !(ready - 0.5..=ready + 1. + MOD_WRITE_S).contains(&list) || folder > list + 1. {
        return Err("a mod was switched, added or removed while the game ran".into());
    }
    Ok(())
}

fn write_stamp(user: &Path, text: &str) -> io::Result<()> {
    // (a power cut must not leave a stamp for a store that never reached the disk)
    open_plain(&user.join(STORE))?.sync_all()?;
    let tmp = user.join(format!("{STAMP}.bnge-tmp"));
    was_there(fs::remove_file(&tmp))?; // (left over; a link itself goes, not what it points to)
    let mut f = File::create_new(&tmp)?;
    f.write_all(text.as_bytes())
        .and_then(|()| f.sync_all())
        .and_then(|()| fs::rename(&tmp, user.join(STAMP)))
        .inspect_err(|_| {
            let _ = fs::remove_file(&tmp);
        })
}

/// After the game's end: record the store as good, or say why not. code: the exit code of the process the launcher
/// started; alone: no game runs any more, certainly.
pub fn end(
    i: &Inputs,
    before: &Before,
    code: Option<i32>,
    alone: bool,
    limits: Limits,
) -> Result<(), String> {
    match code {
        Some(0) => (),
        Some(c) => return Err(format!("the game ended with code {c}")),
        None => return Err("how the game ended is not known".into()),
    }
    if !alone {
        return Err("another game still runs, or that could not be told".into());
    }
    plain_places(&i.user).map_err(|e| format!("the shader store's place cannot be used ({e})"))?;
    // (looked at before all else: the stamp names this state, so whatever changes the store from here on shows at the next
    // start)
    let now = store(&i.user)
        .map_err(|e| format!("the shader store cannot be read ({e})"))?
        .ok_or("the game left no shader store")?;
    let (start, ready) = session(&i.user, before)?;
    if before.empty && now.changed < i128::from(start) * SECOND {
        return Err("the shader store is older than the game's start".into());
    }
    mods_quiet(&i.user, start, ready)?;
    match digest(i, limits) {
        Ok(d) if d == before.digest => (),
        Ok(_) => return Err("the game's files or a mod changed while it ran".into()),
        Err(e) => return Err(format!("not everything could be checked ({e})")),
    }
    write_stamp(&i.user, &stamp_text(&before.digest, &now))
        .map_err(|e| format!("it cannot be recorded ({e})"))
}

#[cfg(all(test, unix))]
#[path = "shader_stamp_tests.rs"]
mod tests;
