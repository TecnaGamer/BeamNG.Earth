//! May the native Linux game load its store of translated shaders (temp/shaders/shaders.vk.db) at this start?
//!
//! The game keys that store by shader path, stage and macros, not by the shader's text, so a changed shader file can
//! be served from an old build. The launcher therefore passes -noLoadShaderCache, which costs a slow start. This
//! module proves the one case where that is not needed: nothing that feeds the store changed since a start that
//! ended well and wrote it. Every doubt and every error ends in "pass the flag". Nothing here compares times as
//! older or newer except against the game's own log of the same session, so a clock set back proves nothing.
use sha2::{Digest, Sha256};
use std::ffi::OsStr;
use std::fmt::Write as _;
use std::fs::{self, File, FileType, Metadata};
use std::io::{self, Read, Seek, SeekFrom, Write as _};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

pub const FORMAT: &str = "bnge-shader-stamp 1";
pub const STORE: &str = "temp/shaders/shaders.vk.db";
pub const STAMP: &str = "temp/shaders/shaders.vk.db.bnge-stamp";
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
/// A session shorter than this proves little: the game may have been closed while it was still loading.
const SESSION_MIN_S: f64 = 60.;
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
    store: Option<State>,
    log: Option<String>,
    previous_log: Option<String>,
    /// The start was proven, so the game may load the store.
    proven: bool,
}

pub struct Start {
    pub proven: bool,
    pub why: String,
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

fn state(m: &Metadata) -> io::Result<State> {
    let (modified, changed) = times(m)?;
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

/// The store as it is, None when it is missing, empty or no file.
fn store(user: &Path) -> io::Result<Option<State>> {
    match known(&user.join(STORE))? {
        Some(m) if m.is_file() && m.len() > 0 => state(&m).map(Some),
        _ => Ok(None),
    }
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
        if Instant::now() > self.until {
            return Err(other("too slow"));
        }
        Ok(())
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

    fn file(&mut self, path: &Path, rel: &[u8], m: &Metadata, bytes: bool) -> io::Result<()> {
        self.stat(b"file", rel, m)?;
        if bytes {
            let text = fs::read(path)?;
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
        self.count()?;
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
            self.item(&[b"link", rel, &raw(fs::read_link(path)?.as_os_str())]);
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

fn json(path: &Path) -> io::Result<Option<serde_json::Value>> {
    match fs::read(path) {
        Ok(b) => serde_json::from_slice(&b)
            .map(Some)
            .map_err(io::Error::other),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

/// The mods the player (or BeamMP) switched off: the game mounts every other one. The rest of the list is made from
/// the files themselves, at each start.
fn mods_off(user: &Path) -> io::Result<Vec<String>> {
    let Some(list) = json(&user.join("mods/db.json"))? else {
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
fn all_mods_off(user: &Path) -> io::Result<bool> {
    let settings = json(&user.join("settings/settings.json"))?;
    Ok(settings
        .is_some_and(|s| s.get("disableModsAfterUpdate") == Some(&serde_json::Value::Bool(true))))
}

/// One digest of everything that feeds the store.
pub fn digest(i: &Inputs, limits: Limits) -> io::Result<[u8; 32]> {
    let mut w = Walk::new(limits);
    w.item(&[FORMAT.as_bytes()]);
    for p in [&i.game, &i.user] {
        w.item(&[b"folder", &raw(fs::canonicalize(p)?.as_os_str())]);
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
    w.folder(&i.game, b"game", Take::Everything, 0, &GAME_NAMES_ONLY)?;
    let names = Take::Shaders { bytes: false };
    for name in GAME_NAMES_ONLY {
        w.root(&i.game.join(name), format!("game/{name}").as_bytes(), names)?;
    }
    for rel in &i.patched {
        match fs::read(i.game.join(rel)) {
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
    for name in mods_off(&i.user)? {
        w.item(&[b"off", name.as_bytes()]);
    }
    w.item(&[b"all off", &[u8::from(all_mods_off(&i.user)?)]]);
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

/// Read at most `max` bytes from the start.
fn head(path: &Path, max: u64) -> io::Result<Vec<u8>> {
    let mut out = Vec::new();
    File::open(path)?.take(max).read_to_end(&mut out)?;
    Ok(out)
}

fn tail(path: &Path, max: u64) -> io::Result<Vec<u8>> {
    let mut f = File::open(path)?;
    let len = f.metadata()?.len();
    f.seek(SeekFrom::Start(len.saturating_sub(max)))?;
    let mut out = Vec::new();
    f.take(max).read_to_end(&mut out)?;
    Ok(out)
}

/// A log's first line: it names the start's time and the game's build.
fn header(path: &Path) -> io::Result<Option<String>> {
    match head(path, 512) {
        Ok(b) => Ok(Some(
            String::from_utf8_lossy(&b)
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
    match fs::remove_file(user.join(STAMP)) {
        Err(e) if e.kind() != io::ErrorKind::NotFound => Err(e),
        _ => Ok(()),
    }
}

/// Just before the spawn: is the store proven, and what the end is compared with. alone: no other game runs now.
pub fn begin(i: &Inputs, alone: bool, limits: Limits) -> Start {
    let flag = |why: String| Start {
        proven: false,
        why,
        before: None,
    };
    let stamp = head(&i.user.join(STAMP), 4096);
    if let Err(e) = forget(&i.user) {
        return flag(format!("the last start's record cannot be removed ({e})"));
    }
    if !alone {
        return flag("another game seems to be running".into());
    }
    let read = || -> io::Result<_> {
        let log = header(&i.user.join(LOG))?;
        let previous = header(&i.user.join(PREVIOUS_LOG))?;
        // (the store first: whatever is written while the files are read shows as a change)
        Ok((store(&i.user)?, log, previous, digest(i, limits)?))
    };
    let (store, log, previous_log, digest) = match read() {
        Ok(x) => x,
        Err(e) => return flag(format!("not everything could be checked ({e})")),
    };
    let why = match (&stamp, &store) {
        (Err(_), _) => Some("no earlier start that ended well is on record"),
        (_, None) => Some("the game's shader store is not there"),
        (Ok(text), Some(s)) if text == stamp_text(&digest, s).as_bytes() => None,
        (Ok(text), Some(s)) => {
            let text = String::from_utf8_lossy(text);
            let line = |n: usize| text.lines().nth(n).unwrap_or_default().to_owned();
            let now = stamp_text(&digest, s);
            let now: Vec<&str> = now.lines().collect();
            Some(if line(0) != now[0] || line(3) != now[3] {
                "the last start's record is not readable"
            } else if line(1) != now[1] {
                "the game, a mod or a start option changed since the last start that ended well"
            } else {
                "the game's shader store changed since the last start that ended well"
            })
        }
    };
    let proven = why.is_none();
    Start {
        proven,
        why: why
            .unwrap_or("nothing that feeds the game's shader store changed since the last start that ended well")
            .into(),
        before: Some(Before {
            digest,
            store,
            log,
            previous_log,
            proven,
        }),
    }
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

/// The session's own log: one start, ours, ended by the game itself. Gives (start in s since 1970, s from there to the
/// game's mod start-up).
fn session(user: &Path, before: &Before) -> Result<(i64, f64), String> {
    const STARTED: &str = "Log started - ";
    let path = user.join(LOG);
    let read = |r: io::Result<Vec<u8>>| {
        r.map(|b| String::from_utf8_lossy(&b).into_owned())
            .map_err(|e| format!("the game's log cannot be read ({e})"))
    };
    let first = read(head(&path, 2 << 20))?;
    let last = read(tail(&path, 64 << 10))?;
    let title = first.lines().next().unwrap_or_default();
    let now = header(&path).map_err(|e| e.to_string())?;
    if now == before.log || !title.contains(STARTED) {
        return Err("the game wrote no log of its own in this user folder".into());
    }
    let previous = header(&user.join(PREVIOUS_LOG)).map_err(|e| e.to_string())?;
    let expected = if before.log.is_some() {
        &before.log
    } else {
        &before.previous_log
    };
    let restarted = |t: &str| t.lines().skip(1).any(|l| l.contains(STARTED));
    if &previous != expected || restarted(&first) || restarted(&last) {
        return Err("another game was started meanwhile".into());
    }
    let end = last
        .lines()
        .rfind(|l| !l.trim().is_empty())
        .unwrap_or_default();
    if !end.contains("|shutdown| This part of shutdown procedure took") {
        return Err("the game's log does not end with its own shutdown".into());
    }
    if seconds(end).is_none_or(|s| s < SESSION_MIN_S) {
        return Err("the game was closed early".into());
    }
    if !before.proven && !first.contains("skipping shader cache load") {
        return Err("the game's log does not say that it skipped its shader store".into());
    }
    let start = title
        .rsplit(" - ")
        .find_map(|p| stamp_time(p.trim_end_matches(['-', ' '])))
        .ok_or("the start's time in the game's log is not understood")?;
    let mut ready = first.lines().filter(|l| {
        l.contains("initDB|") && l.contains("Notification") && l.contains("to callback")
    });
    match (ready.next().and_then(seconds), ready.next()) {
        (Some(s), None) => Ok((start, s)),
        (None, _) => Err("the game's log does not show its mods being loaded".into()),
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

/// Were the store's bytes written in this session? Its time of writing moved and lies after the start by the game's log.
/// A chmod, a hard link or a rename moves the change time only, and says nothing about who wrote what is in there.
fn written(before: Option<&State>, now: &State, start: i64) -> bool {
    before.is_none_or(|b| b.modified != now.modified) && now.modified >= i128::from(start) * SECOND
}

fn write_stamp(user: &Path, text: &str) -> io::Result<()> {
    // (a power cut must not leave a stamp for a store that never reached the disk)
    File::open(user.join(STORE))?.sync_all()?;
    let path = user.join(STAMP);
    let tmp = user.join(format!("{STAMP}.bnge-tmp"));
    let write = || {
        let mut f = File::create(&tmp)?;
        f.write_all(text.as_bytes())?;
        f.sync_all()?;
        fs::rename(&tmp, &path)
    };
    write().inspect_err(|_| {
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
    // (looked at before all else: the stamp names this state, so whatever changes the store from here on shows at the next
    // start)
    let now = store(&i.user)
        .map_err(|e| format!("the shader store cannot be read ({e})"))?
        .ok_or("the game left no shader store")?;
    let (start, ready) = session(&i.user, before)?;
    // (a proven store the game left as it was is still the proven one)
    let untouched = before.proven && before.store == Some(now);
    if !untouched && !written(before.store.as_ref(), &now, start) {
        return Err("the game did not write its shader store".into());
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
