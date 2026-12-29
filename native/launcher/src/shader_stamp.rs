//! May the native Linux game load its store of translated shaders (temp/shaders/shaders.vk.db) at this start?
//!
//! The game keys that store by shader path, stage and macros, not by the shader's text, so a changed shader file can
//! be served from an old build. The launcher therefore passes -noLoadShaderCache, which costs a slow start. This
//! module proves the one case where that is not needed: nothing that feeds the store changed since a start that
//! ended well and wrote it. Every doubt and every error ends in "pass the flag".
//!
//! Who wrote the store is never argued from file times or names. Once a start is known to run, the store is deleted
//! (Record::started), so one that is there at the end was written after that; and from then on every process of the
//! game that is seen must come from the one the launcher spawned (Record::look). Nothing is renamed or given back, and
//! all of it happens in one folder, opened before the start (Place). What is left to show at the end is that the game's
//! files, the mods and the game itself were the same all through the session.
use sha2::{Digest, Sha256};
use std::ffi::{CStr, OsStr};
use std::fmt::Write as _;
use std::fs::{self, File, FileType, Metadata};
use std::io::{self, BufRead, BufReader, Read, Write as _};
use std::mem::MaybeUninit;
use std::os::fd::{AsRawFd, FromRawFd, RawFd};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, Instant};

pub const FORMAT: &str = "bnge-shader-stamp 3";
/// The store's folder in the user folder, one step after the other, and the names in it that are ours to touch.
const FOLDERS: [&CStr; 2] = [c"temp", c"shaders"];
const STORE: &CStr = c"shaders.vk.db";
const STAMP: &CStr = c"shaders.vk.db.bnge-stamp";
const STAMP_NEW: &CStr = c"shaders.vk.db.bnge-stamp.bnge-tmp";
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
/// The launcher looks every 3 s. After a longer hole a game that came and went could have been missed; the fastest
/// start kept so far had its menu after 6 s.
const LOOK_GAP_S: f64 = 8.;
const PARENTS: usize = 64;
/// A start without the flag loses its store too once it runs: the game has loaded it long before, and should write it
/// whole when it quits. Should a game check show that it does not: false. Such a start then keeps its proven store, and
/// for the time before it is known to run rests on "our game writes the whole store at a clean quit".
const PROVEN_STORE_GOES_TOO: bool = true;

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

/// One start under watch: what was true just before it, and what was seen since.
#[derive(Debug)]
pub struct Record {
    digest: [u8; 32],
    log: Option<String>,
    previous_log: Option<String>,
    place: Place,
    proven: bool,
    /// Why this session cannot be recorded any more.
    spoilt: Option<String>,
    /// A process of our own game was there.
    seen: bool,
    /// When the last look began.
    looked: Option<f64>,
    /// The store at the last look with our start ended and no game there.
    left: Option<State>,
}

/// What the launcher's one query of the processes gave.
pub struct Look<'a> {
    /// The process the launcher spawned, None once it has ended (asked before the query).
    pub ours: Option<u32>,
    /// The game's processes, whoever started them.
    pub games: &'a [u32],
    /// A game is there: one of these, or one only known by its connection to the world server.
    pub seen: bool,
    /// Seconds before and after the query, by a clock that never goes back.
    pub from: f64,
    pub to: f64,
    /// /proc
    pub proc: &'a Path,
}

pub struct Start {
    pub proven: bool,
    pub why: String,
    /// None: this start cannot be recorded.
    pub record: Option<Record>,
}

fn other(text: impl Into<String>) -> io::Error {
    io::Error::other(text.into())
}

pub fn raw(s: &OsStr) -> Vec<u8> {
    s.as_bytes().to_vec()
}

fn nanoseconds(s: i64, n: i64) -> i128 {
    i128::from(s) * SECOND + i128::from(n)
}

fn state(m: &Metadata) -> State {
    let s = State {
        size: m.len(),
        modified: nanoseconds(m.mtime(), m.mtime_nsec()),
        changed: nanoseconds(m.ctime(), m.ctime_nsec()),
    };
    #[cfg(test)]
    if tests::NO_TIMES.get() {
        return State {
            modified: 0,
            changed: 0,
            ..s
        };
    }
    s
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

fn done(r: libc::c_int) -> io::Result<libc::c_int> {
    if r < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(r)
}

/// temp/shaders of the user folder, held open from the check before a start to the record after it. Wherever its path
/// leads meanwhile: only names in this one folder are looked at, deleted or written.
#[derive(Debug)]
struct Place(File);

impl Place {
    /// Each folder is opened in the one before it, a link never followed: through one another profile's game could write
    /// the store, and we would delete or write somebody else's files. make: a missing one is made.
    fn open(user: &Path, make: bool) -> io::Result<Self> {
        let mut at = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
            .open(fs::canonicalize(user)?)?;
        for name in FOLDERS {
            if make {
                // SAFETY: a folder held open, a name that ends with a 0
                match done(unsafe { libc::mkdirat(at.as_raw_fd(), name.as_ptr(), 0o777) }) {
                    Err(e) if e.kind() != io::ErrorKind::AlreadyExists => return Err(e),
                    _ => (),
                }
            }
            let next = open_in(at.as_raw_fd(), name, libc::O_RDONLY | libc::O_DIRECTORY);
            at = next.map_err(|e| match e.raw_os_error() {
                Some(libc::ELOOP | libc::ENOTDIR) => {
                    other(format!("{} is a link or no folder", name.to_string_lossy()))
                }
                _ => e,
            })?;
        }
        Ok(Self(at))
    }

    /// None: not there. A link, a pipe or a folder of that name is an error.
    fn state(&self, name: &CStr) -> io::Result<Option<State>> {
        let mut st = MaybeUninit::<libc::stat>::uninit();
        // SAFETY: a folder held open, a name that ends with a 0, room for the answer
        let r = unsafe {
            libc::fstatat(
                self.0.as_raw_fd(),
                name.as_ptr(),
                st.as_mut_ptr(),
                libc::AT_SYMLINK_NOFOLLOW,
            )
        };
        match done(r) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            r => r?,
        };
        // SAFETY: the call above went well, so it filled this
        let st = unsafe { st.assume_init() };
        if st.st_mode & libc::S_IFMT != libc::S_IFREG {
            let name = name.to_string_lossy();
            return Err(other(format!("{name} is a link or no plain file")));
        }
        Ok(Some(State {
            size: st.st_size as u64,
            modified: nanoseconds(st.st_mtime, st.st_mtime_nsec),
            changed: nanoseconds(st.st_ctime, st.st_ctime_nsec),
        }))
    }

    /// The store as it is, None when it is missing or empty.
    fn store(&self) -> io::Result<Option<State>> {
        Ok(self.state(STORE)?.filter(|s| s.size > 0))
    }

    /// Opened for reading, without waiting, and surely a file on a disk.
    fn open_file(&self, name: &CStr) -> io::Result<File> {
        let f = open_in(self.0.as_raw_fd(), name, libc::O_RDONLY | libc::O_NONBLOCK)?;
        plain(f, &name.to_string_lossy())
    }

    /// The name is gone afterwards. Another name of the same file (a hard link) keeps its bytes and means nothing here.
    fn delete(&self, name: &CStr) -> io::Result<()> {
        // SAFETY: a folder held open, a name that ends with a 0
        match done(unsafe { libc::unlinkat(self.0.as_raw_fd(), name.as_ptr(), 0) }) {
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
            _ => (),
        }
        match self.state(name)? {
            None => Ok(()),
            Some(_) => Err(other("it is there again")),
        }
    }

    /// Does the user folder's own path lead to this folder now?
    fn still_there(&self, user: &Path) -> io::Result<bool> {
        let id = |p: &Self| p.0.metadata().map(|m| (m.dev(), m.ino()));
        Ok(id(&Self::open(user, false)?)? == id(self)?)
    }

    /// The stamp for a store in this state.
    fn write_stamp(&self, text: &str, store: &State) -> io::Result<()> {
        let f = self.open_file(STORE)?;
        if state(&f.metadata()?) != *store {
            return Err(other("the store changed after the game had ended"));
        }
        // (a power cut must not leave a stamp for a store that never reached the disk)
        f.sync_all()?;
        self.delete(STAMP_NEW)?; // (left over; a link itself goes, not what it points to)
        let how = libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL;
        let mut f = open_in(self.0.as_raw_fd(), STAMP_NEW, how)?;
        let (at, new, name) = (self.0.as_raw_fd(), STAMP_NEW.as_ptr(), STAMP.as_ptr());
        f.write_all(text.as_bytes())
            .and_then(|()| f.sync_all())
            // SAFETY: a folder held open, names that end with a 0
            .and_then(|()| done(unsafe { libc::renameat(at, new, at, name) }).map(drop))
            .inspect_err(|_| {
                let _ = self.delete(STAMP_NEW);
            })
    }
}

/// A name in an open folder; a link is never followed.
fn open_in(folder: RawFd, name: &CStr, how: libc::c_int) -> io::Result<File> {
    let how = how | libc::O_NOFOLLOW | libc::O_CLOEXEC;
    // SAFETY: a name that ends with a 0; the descriptor is new and nobody else's
    unsafe {
        done(libc::openat(
            folder,
            name.as_ptr(),
            how,
            0o644 as libc::c_uint,
        ))
        .map(|fd| File::from_raw_fd(fd))
    }
}

fn plain(f: File, name: &str) -> io::Result<File> {
    if !f.metadata()?.is_file() {
        return Err(other(format!("{name} is no plain file")));
    }
    Ok(f)
}

/// Opened without waiting (a pipe nobody writes to would block for ever), and surely a file on a disk.
fn open_plain(path: &Path) -> io::Result<File> {
    let mut how = fs::OpenOptions::new();
    how.read(true).custom_flags(libc::O_NONBLOCK);
    plain(how.open(path)?, &path.to_string_lossy())
}

fn in_time(until: Instant) -> io::Result<()> {
    if Instant::now() > until {
        return Err(other("too slow"));
    }
    Ok(())
}

/// A whole small file.
fn read_plain(path: &Path, max: u64, until: Instant) -> io::Result<Vec<u8>> {
    read_all(open_plain(path)?, &path.to_string_lossy(), max, until)
}

fn read_all(f: File, name: &str, max: u64, until: Instant) -> io::Result<Vec<u8>> {
    let mut out = Vec::new();
    let mut f = f.take(max + 1);
    while f.by_ref().take(PIECE).read_to_end(&mut out)? > 0 {
        in_time(until)?;
    }
    if out.len() as u64 > max {
        return Err(other(format!("{name} is too large")));
    }
    Ok(out)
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
        let s = state(m);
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
        let path = words
            .next()
            .map(|p| PathBuf::from(std::ffi::OsString::from_vec(p.clone())))
            .filter(|p| p.is_absolute());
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

/// Take the last start's stamp away and do nothing else (the check is switched off).
pub fn forget(user: &Path) -> io::Result<()> {
    match Place::open(user, false) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
        Ok(place) => place.delete(STAMP),
    }
}

/// Just before the spawn: is the store proven, and what the end is compared with. alone: no other game runs now. Its
/// error is no answer but the caller's own (the player stopped the app): it goes on. Only the stamp is deleted here: a
/// start that fails leaves the store as it was, for the game started by Steam instead.
pub fn begin<E>(
    i: &Inputs,
    alone: impl FnOnce() -> Result<bool, E>,
    limits: Limits,
) -> Result<Start, E> {
    let flag = |why: String| {
        Ok(Start {
            proven: false,
            why,
            record: None,
        })
    };
    // (first of all: nothing is touched in a folder the game does not use)
    let place = game_uses(i).and_then(|_| Place::open(&i.user, true));
    let place = match place.and_then(|p| p.state(STORE).and(p.state(STAMP)).map(|_| p)) {
        Err(e) => return flag(format!("the shader store's place cannot be used ({e})")),
        Ok(place) => place,
    };
    let stamp = place
        .open_file(STAMP)
        .and_then(|f| read_all(f, "the record", STAMP_MAX, Instant::now() + limits.time));
    if let Err(e) = place.delete(STAMP) {
        return flag(format!("the last start's record cannot be removed ({e})"));
    }
    let digest = digest(i, limits);
    // (after the walk, which can take seconds, and before the store is looked at: a game begun meanwhile is seen, and what
    // one that ended meanwhile wrote shows as a change)
    if !alone()? {
        return flag("another game seems to be running".into());
    }
    let look = || -> io::Result<_> {
        let logs = [
            header(&i.user.join(LOG))?,
            header(&i.user.join(PREVIOUS_LOG))?,
        ];
        Ok((digest?, logs, place.store()?))
    };
    let (digest, [log, previous_log], store) = match look() {
        Err(e) => return flag(format!("not everything could be checked ({e})")),
        Ok(all) => all,
    };
    let why = match (&stamp, &store) {
        (Err(_), _) => Some("no earlier start that ended well is on record"),
        (_, None) => Some("the game's shader store is not there"),
        (Ok(text), Some(s)) => difference(text, &stamp_text(&digest, s)),
    };
    Ok(Start {
        proven: why.is_none(),
        why: why
            .unwrap_or("nothing that feeds the game's shader store changed since the last start that ended well")
            .into(),
        record: Some(Record {
            digest,
            log,
            previous_log,
            place,
            proven: why.is_none(),
            spoilt: None,
            seen: false,
            looked: None,
            left: None,
        }),
    })
}

/// The parent of a process: the second field after its name, which can hold spaces and brackets.
fn parent(proc: &Path, pid: u32) -> io::Result<u32> {
    let text = fs::read(proc.join(pid.to_string()).join("stat"))?;
    let name_ends = text.iter().rposition(|&b| b == b')').unwrap_or(0);
    String::from_utf8_lossy(&text[name_ends..])
        .split_ascii_whitespace()
        .nth(2)
        .and_then(|p| p.parse().ok())
        .ok_or_else(|| other("not understood"))
}

/// Does its chain of parents lead to ours? None: the process itself is gone.
fn comes_from(proc: &Path, pid: u32, ours: Option<u32>) -> Option<bool> {
    let mut at = pid;
    for _ in 0..PARENTS {
        if Some(at) == ours {
            return Some(true);
        }
        match parent(proc, at) {
            Ok(p) if p > 1 => at = p,
            Ok(_) => return Some(false),
            Err(e) if at == pid => {
                let gone =
                    e.kind() == io::ErrorKind::NotFound || e.raw_os_error() == Some(libc::ESRCH);
                return if gone { None } else { Some(false) };
            }
            Err(_) => at = pid, // (that parent ended meanwhile: its child has another one now)
        }
    }
    Some(false)
}

impl Record {
    fn spoil(&mut self, why: impl Into<String>) {
        self.spoilt.get_or_insert(why.into());
    }

    /// The start is known to run: the first look, and the store of before goes, unless somebody else's game is there.
    /// (A store that is there by now says nothing: the game writes it as soon as a level is loaded.)
    pub fn started(&mut self, l: &Look) {
        self.look(l);
        if l.ours.is_none() {
            self.spoil("the game ended as soon as it had started");
        }
        if self.spoilt.is_none() && (!self.proven || PROVEN_STORE_GOES_TOO) {
            if let Err(e) = self.place.delete(STORE) {
                self.spoil(format!("the old shader store cannot be deleted ({e})"));
            }
        }
    }

    /// Any game may write this store (another profile's folder can lead here). So every one seen must come from the
    /// process we spawned while that one runs: a wrapper may outlive our game, and an id can be used again.
    pub fn look(&mut self, l: &Look) {
        if self.spoilt.is_some() {
            return;
        }
        // (what no look could have shown lies between the start of the last query and the end of this one)
        if self
            .looked
            .replace(l.from)
            .is_some_and(|last| l.to - last > LOOK_GAP_S)
        {
            return self.spoil("the launcher could not watch all the time");
        }
        let mut foreign = l.ours.is_none() && l.seen && l.games.is_empty();
        for &pid in l.games {
            match comes_from(l.proc, pid, l.ours) {
                Some(true) => self.seen = true,
                Some(false) => foreign = true,
                None => (),
            }
        }
        if foreign {
            return self.spoil("another game ran meanwhile");
        }
        if l.ours.is_none() && !l.seen {
            match self.place.store() {
                Ok(left) => self.left = left,
                Err(e) => self.spoil(format!("the shader store cannot be used ({e})")),
            }
        }
    }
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
fn session(user: &Path, before: &Record) -> Result<(i64, f64), String> {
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
        Ok((state(&m).changed - i128::from(start) * SECOND) as f64 / SECOND as f64)
    };
    let read = |p: &str| time(p).map_err(|e| format!("{p} cannot be checked ({e})"));
    let (list, folder) = (read("mods/db.json")?, read("mods")?);
    // (the log's start time has no fraction)
    if !(ready - 0.5..=ready + 1. + MOD_WRITE_S).contains(&list) || folder > list + 1. {
        return Err("a mod was switched, added or removed while the game ran".into());
    }
    Ok(())
}

/// After the game's end, seen by the launcher: record the store as good, or say why not. code: the exit code of the
/// process the launcher spawned. The stamp names the store as the last look saw it, so whatever wrote it later shows at
/// the next start.
pub fn end(i: &Inputs, before: &Record, code: Option<i32>, limits: Limits) -> Result<(), String> {
    if let Some(why) = &before.spoilt {
        return Err(why.clone());
    }
    match code {
        Some(0) => (),
        Some(c) => return Err(format!("the game ended with code {c}")),
        None => return Err("how the game ended is not known".into()),
    }
    if !before.seen {
        return Err("no process of the game was seen".into());
    }
    let store = before.left.ok_or("the game left no shader store")?;
    let (start, ready) = session(&i.user, before)?;
    mods_quiet(&i.user, start, ready)?;
    match digest(i, limits) {
        Ok(d) if d == before.digest => (),
        Ok(_) => return Err("the game's files or a mod changed while it ran".into()),
        Err(e) => return Err(format!("not everything could be checked ({e})")),
    }
    match before.place.still_there(&i.user) {
        Ok(true) => (),
        Ok(false) => return Err("the shader store's folder was replaced while the game ran".into()),
        Err(e) => return Err(format!("the shader store's place cannot be used ({e})")),
    }
    let text = stamp_text(&before.digest, &store);
    let written = before.place.write_stamp(&text, &store);
    written.map_err(|e| format!("it cannot be recorded ({e})"))
}

#[cfg(test)]
#[path = "shader_stamp_tests.rs"]
mod tests;
