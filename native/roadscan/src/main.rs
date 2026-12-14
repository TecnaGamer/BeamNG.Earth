//! roadscan: the corridor road scanner's core (tools/roadscan/roadscan.py is the glue: corridor, builds, packs, report).
//!
//!   roadscan scan INDEX OUTDIR [--threads N] [--tiles KEY,KEY] [--force] [--prune]
//!       every tile of INDEX (pack.rs) scanned: its scene with its neighbours (scene.rs), the M0 audit's located cells
//!       (roadsys audit::audit_findings) and the scanner's own checks (checks.rs), the findings inside the tile's own
//!       quad written to OUTDIR/tiles/KEY.tsv (and its audit metrics to KEY.audit.json); tiles already scanned are kept
//!       (resumable); one thread per tile, the output the same with any thread count. Tiles of OUTDIR not in INDEX are
//!       removed, but a scan refuses (--prune overrides) when over half of the stamped tiles there are not in INDEX.
//!       Known limit: the issues.tsv stamp (rank) only catches a version change: tiles rescanned by hand under the same
//!       version after rank are not noticed, so run rank again after any scan.
//!   roadscan rank OUTDIR [--route ROUTE.bin] [--halfwidth M]
//!       every tile's findings clustered into issues (rank.rs): OUTDIR/issues.json, issues.tsv, summary.tsv.
//!   roadscan compare A_DIR B_DIR OUTDIR
//!       two states' issues on the same corridor (only tiles scanned in both): OUTDIR/compare.json, compare.tsv;
//!       exits 1 when B has new or worse issues of severity 2 or more.
//!   roadscan report SCAN_DIR [--against SCAN_DIR] [--top N] [--title T] [--miles M] [--px PX]
//!       the browsable report (report.rs): SCAN_DIR/report/index.html, the aerials it wants in report/aerials.tsv.
//!   roadscan tiles LINES.txt OUT.tsv [--halfwidth M] [--clip A,B] [--route-out ROUTE.bin] [--route-txt ROUTE.txt]
//!       a corridor's geotiles (corridor.rs).
//!   roadscan plan INDEX LAT LON HALF_M PX OUT.ppm [LAT,LON ...]
//!       a plan view of the built scene round a point, the points marked (plan.rs).
#![allow(dead_code)]     // (format fields read by some commands only)
mod checks;
mod corridor;
mod pack;
mod plan;
mod png;
mod rank;
mod report;
mod scene;

use roadsys::audit::{audit_findings, Finding};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

/// Raised whenever a finding's meaning or a threshold changes; compare refuses two versions.
/// (3: edge_drop, the real step off a lane's free edge; lips no regression of their own. 4: the audit's version 10, the
/// clearance floor by the class of the lane under a structure; every tile's TSV stamped with both versions.)
pub const SCAN_VERSION: u32 = 4;

/// The first line of every tile's TSV: the scanner's and the audit's versions it was written by. A tile without it
/// (before 4) or with another is rescanned on resume, and rank / compare / report refuse a scan dir whose tiles differ.
pub fn stamp() -> String {
    format!("#roadscan scan_version={} audit_version={}", SCAN_VERSION, roadsys::audit::AUDIT_VERSION)
}

/// A tile TSV's stamp (its first line when it is one), None for a legacy tile or one that cannot be read.
fn tile_stamp(path: &Path) -> Option<String> {
    use std::io::BufRead;
    let mut line = String::new();
    std::io::BufReader::new(std::fs::File::open(path).ok()?).read_line(&mut line).ok()?;
    let line = line.trim_end_matches(['\n', '\r']);
    line.starts_with("#roadscan ").then(|| line.to_string())
}

/// The one stamp of every tile in DIR/tiles (None with no tiles); an error for a legacy (unstamped) tile or for tiles
/// of different versions (a scan resumed with another scanner: rescan it).
pub(crate) fn dir_version(dir: &Path) -> Result<Option<String>, String> {
    let mut names: Vec<PathBuf> = std::fs::read_dir(dir.join("tiles")).map(|r| r.filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.extension().map_or(false, |x| x == "tsv")).collect()).unwrap_or_default();
    names.sort();
    let mut seen: std::collections::BTreeMap<String, String> = std::collections::BTreeMap::new();
    for p in &names {
        let Some(st) = tile_stamp(p) else {
            return Err(format!("{}: a tile without a version stamp (scanned before version 4): run `roadscan scan INDEX {}` again \
                                (it rescans such tiles and removes tiles not in the index)", p.display(), dir.display()));
        };
        seen.entry(st).or_insert_with(|| p.display().to_string());
    }
    if seen.len() > 1 {
        let all: Vec<String> = seen.iter().map(|(st, p)| format!("{} (e.g. {})", st, p)).collect();
        return Err(format!("{}: tiles of mixed versions: {}; run `roadscan scan INDEX {}` again with one scanner (it rescans the \
                            tiles of other versions and removes tiles not in the index)", dir.display(), all.join(", "), dir.display()));
    }
    Ok(seen.into_keys().next())
}

/// The audit version in a stamp ("" when it has none).
pub(crate) fn stamp_audit(st: &str) -> &str { st.split(" audit_version=").nth(1).unwrap_or("") }

/// Removes DIR/tiles' outputs (.tsv, .audit.json, .err) of tiles not in the index (an earlier index's: no scan with
/// this one rescans them, and rank would read them with the others). Their keys, sorted.
/// Refused (nothing removed) when more than half of the stamped tiles there would go, unless `allow` (--prune): a wrong
/// INDEX must not wipe a folder silently. Also removes `*.tmpPID` leftovers (an interrupted write_atomic) over a day old.
pub(crate) fn prune_unindexed(dir: &Path, keys: &std::collections::BTreeSet<&str>, allow: bool) -> Result<Vec<String>, String> {
    let tiles = dir.join("tiles");
    let Ok(rd) = std::fs::read_dir(&tiles) else { return Ok(Vec::new()) };
    let files: Vec<(String, PathBuf)> = rd.filter_map(|e| e.ok()).map(|e| (e.file_name().to_string_lossy().to_string(), e.path())).collect();
    let day = std::time::Duration::from_secs(86400);
    for (n, path) in &files {
        let stale = n.rsplit_once(".tmp").map_or(false, |(_, pid)| !pid.is_empty() && pid.bytes().all(|b| b.is_ascii_digit()))
            && std::fs::metadata(path).and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).map_or(false, |a| a > day);
        if stale { let _ = std::fs::remove_file(path); }
    }
    let stamped: Vec<&str> = files.iter().filter_map(|(n, p)| n.strip_suffix(".tsv").filter(|_| tile_stamp(p).is_some())).collect();
    let would = stamped.iter().filter(|k| !keys.contains(*k)).count();
    if !allow && would * 2 > stamped.len() {
        return Err(format!("{} of the {} stamped tiles in {} are not in this index (is it the right INDEX?); pass --prune to remove them",
                           would, stamped.len(), tiles.display()));
    }
    let mut gone: std::collections::BTreeSet<String> = std::collections::BTreeSet::new();
    for (n, path) in &files {
        let Some(key) = [".tsv", ".audit.json", ".err"].iter().find_map(|x| n.strip_suffix(x)) else { continue };
        if keys.contains(key) { continue; }
        if std::fs::remove_file(path).is_ok() { gone.insert(key.to_string()); }
    }
    Ok(gone.into_iter().collect())
}

fn die(msg: String) -> ! { eprintln!("roadscan: {}", msg); std::process::exit(2) }

fn write_atomic(path: &Path, data: &[u8]) -> Result<(), String> {
    let tmp = path.with_extension(format!("tmp{}", std::process::id()));
    std::fs::write(&tmp, data).map_err(|e| format!("{}: {}", tmp.display(), e))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("{}: {}", path.display(), e))
}

/// One tile's findings (its own quad), as TSV lines, and its audit metrics.
fn scan_tile(packs: &mut scene::Packs, ti: usize) -> Result<(String, String), String> {
    let b = scene::build(packs, ti, scene::GROW)?;
    let (metrics, found) = audit_findings(&b.scene);
    let mut mine: Vec<Finding> = found.iter().filter(|f| f.code != "SA" && b.owned(f.x, f.y)).copied().collect();
    checks::mark_kerbs(&b, &found, &mut mine);
    checks::run(&b, &found, &mut mine);
    let mut s = String::new();
    for f in &mine {
        let (lat, lon) = b.latlon(f.x, f.y);
        let (id, cls) = b.lines.get(f.line as usize).map(|l| (l.id.as_str(), l.cls.as_str())).unwrap_or(("", ""));
        let r = rank::Rec { code: f.code.into(), lat, lon, z: f.z, v: f.v, level: f.level, kind: f.kind, mask: f.mask,
                            line: id.replace(['\t', '\n'], " "), cls: cls.replace(['\t', '\n'], " "), tile: b.key.clone() };
        s.push_str(&rank::rec_line(&r));
        s.push('\n');
    }
    Ok((s, metrics.json()))
}

/// The flags of `scan` after INDEX and OUTDIR, read by position: a flag is only an argument that is in flag position,
/// so an OUTDIR named "--prune" or a --tiles value of "--prune" is never the flag.
#[derive(Debug, PartialEq)]
struct ScanFlags { threads: Option<String>, tiles: Option<String>, force: bool, prune: bool }

fn scan_flags(rest: &[String]) -> ScanFlags {
    let mut f = ScanFlags { threads: None, tiles: None, force: false, prune: false };
    let mut it = rest.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--threads" => f.threads = it.next().cloned(),
            "--tiles" => f.tiles = it.next().cloned(),
            "--force" => f.force = true,
            "--prune" => f.prune = true,
            _ => {}
        }
    }
    f
}

fn cmd_scan(args: &[String]) {
    let index = PathBuf::from(&args[0]);
    let out = PathBuf::from(&args[1]);
    let flags = scan_flags(&args[2..]);
    let threads: usize = flags.threads.and_then(|v| v.parse().ok()).unwrap_or(2).max(1);
    let force = flags.force;
    let ix = pack::read_index(&index).unwrap_or_else(|e| die(e));
    let cur = stamp();
    let want: Option<Vec<String>> = flags.tiles.map(|v| v.split(',').map(String::from).collect());
    let todo: Vec<usize> = (0..ix.tiles.len()).filter(|&i| want.as_ref().map_or(true, |w| w.contains(&ix.tiles[i].key)))
        .filter(|&i| force || tile_stamp(&out.join("tiles").join(format!("{}.tsv", ix.tiles[i].key))).as_deref() != Some(cur.as_str()))
        .collect();
    std::fs::create_dir_all(out.join("tiles")).unwrap_or_else(|e| die(format!("{}: {}", out.display(), e)));
    let gone = prune_unindexed(&out, &ix.tiles.iter().map(|t| t.key.as_str()).collect(), flags.prune)
        .unwrap_or_else(|e| die(e));
    if !gone.is_empty() {
        eprintln!("removed the outputs of {} tiles not in the index (an earlier index's): {}{}", gone.len(),
                  gone.iter().take(5).cloned().collect::<Vec<_>>().join(", "), if gone.len() > 5 { ", .." } else { "" });
    }
    let next = AtomicUsize::new(0);
    let done = AtomicUsize::new(0);
    let failed = AtomicUsize::new(0);
    let t0 = std::time::Instant::now();
    std::thread::scope(|sc| {
        for _ in 0..threads.min(todo.len().max(1)) {
            sc.spawn(|| {
                let mut packs = scene::Packs::new(&ix);
                loop {
                    let k = next.fetch_add(1, Ordering::SeqCst);
                    if k >= todo.len() { break; }
                    let ti = todo[k];
                    let key = &ix.tiles[ti].key;
                    let dir = out.join("tiles");
                    match scan_tile(&mut packs, ti) {
                        Ok((tsv, metrics)) => {
                            let r = write_atomic(&dir.join(format!("{}.audit.json", key)), metrics.as_bytes())
                                .and_then(|_| write_atomic(&dir.join(format!("{}.tsv", key)), format!("{}\n{}\n{}", cur, rank::HEADER, tsv).as_bytes()));
                            if let Err(e) = r { eprintln!("{}: {}", key, e); failed.fetch_add(1, Ordering::SeqCst); }
                            let _ = std::fs::remove_file(dir.join(format!("{}.err", key)));
                        }
                        Err(e) => {
                            eprintln!("{}: {}", key, e);
                            let _ = std::fs::write(dir.join(format!("{}.err", key)), e);
                            // a stale tile's old output goes with it (rank would mix it with this version's tiles)
                            let tsv = dir.join(format!("{}.tsv", key));
                            if tile_stamp(&tsv).as_deref() != Some(cur.as_str()) {
                                let _ = std::fs::remove_file(&tsv);
                                let _ = std::fs::remove_file(dir.join(format!("{}.audit.json", key)));
                            }
                            failed.fetch_add(1, Ordering::SeqCst);
                        }
                    }
                    let d = done.fetch_add(1, Ordering::SeqCst) + 1;
                    if d % 50 == 0 || d == todo.len() {
                        eprintln!("scanned {}/{} tiles, {:.0} s", d, todo.len(), t0.elapsed().as_secs_f64());
                    }
                }
            });
        }
    });
    let summary = format!("{{\"scan_version\":{},\"audit_version\":{},\"tiles\":{},\"scanned\":{},\"failed\":{},\"seconds\":{:.1},\"threads\":{}}}\n",
        SCAN_VERSION, roadsys::audit::AUDIT_VERSION, ix.tiles.len(), todo.len(), failed.load(Ordering::SeqCst),
        t0.elapsed().as_secs_f64(), threads);
    write_atomic(&out.join("scan.json"), summary.as_bytes()).unwrap_or_else(|e| die(e));
    if failed.load(Ordering::SeqCst) > 0 { std::process::exit(1); }
}

fn read_tiles(dir: &Path) -> Vec<rank::Rec> {
    let mut names: Vec<PathBuf> = std::fs::read_dir(dir.join("tiles")).map(|r| r.filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.extension().map_or(false, |x| x == "tsv")).collect()).unwrap_or_default();
    names.sort();
    let mut recs = Vec::new();
    for p in names {
        let s = std::fs::read_to_string(&p).unwrap_or_else(|e| die(format!("{}: {}", p.display(), e)));
        recs.extend(s.lines().filter_map(rank::parse_rec));
    }
    recs
}

/// Whether `rank` was given --deck-drop: only in flag position (after OUTDIR, not as a value of --route / --halfwidth).
fn rank_flag_deck(rest: &[String]) -> bool {
    let mut deck = false;
    let mut it = rest.iter();
    while let Some(a) = it.next() {
        match a.as_str() { "--route" | "--halfwidth" => { it.next(); } "--deck-drop" => deck = true, _ => {} }
    }
    deck
}

/// The first lines of issues.tsv: the stamp, then (only when ranked with --deck-drop) a mode marker, then the header.
fn issues_head(stamp_line: &str, deck: bool) -> String {
    format!("{}\n{}{}\n", stamp_line, if deck { "#deck_drop=1\n" } else { "" }, rank::ISSUE_HEADER)
}

fn cmd_rank(args: &[String]) {
    let dir = PathBuf::from(&args[0]);
    let opt = |f: &str| args.iter().position(|a| a == f).and_then(|i| args.get(i + 1)).cloned();
    let route = opt("--route").map(|p| rank::Route::new(&pack::read_route(Path::new(&p)).unwrap_or_else(|e| die(e))));
    let halfwidth: f64 = opt("--halfwidth").and_then(|v| v.parse().ok()).unwrap_or(40.0);
    let st = dir_version(&dir).unwrap_or_else(|e| die(e));
    let recs = read_tiles(&dir);
    let tiles: std::collections::BTreeSet<&str> = recs.iter().map(|r| r.tile.as_str()).collect();
    let n_tiles = std::fs::read_dir(dir.join("tiles")).map(|r| r.filter_map(|e| e.ok())
        .filter(|e| e.path().extension().map_or(false, |x| x == "tsv")).count()).unwrap_or(0);
    let issues = rank::rank_opts(&recs, route.as_ref(), halfwidth, rank_flag_deck(&args[1..]));
    let mut by: std::collections::BTreeMap<&str, [usize; 4]> = std::collections::BTreeMap::new();
    for i in &issues { by.entry(i.kind).or_default()[i.sev as usize] += 1; }
    let mut j = format!("{{\"scan_version\":{},\"audit_version\":{},\"tiles\":{},\"tiles_with_findings\":{},\"findings\":{},\"route_miles\":{},\"halfwidth_m\":{},\"by_kind\":{{",
        SCAN_VERSION, rank::json_str(st.as_deref().map_or("", stamp_audit)), n_tiles, tiles.len(), recs.len(), rank::num(route.as_ref().map_or(f64::NAN, |r| r.len_m() / 1609.344)), halfwidth);
    for (k, (kind, c)) in by.iter().enumerate() {
        if k > 0 { j.push(','); }
        j.push_str(&format!("{}:{{\"minor\":{},\"major\":{},\"critical\":{}}}", rank::json_str(kind), c[1], c[2], c[3]));
    }
    j.push_str("},\"issues\":[\n");
    // (issues.tsv's first line: the stamp of the tiles it was ranked from; compare and report refuse it when the tiles
    // have another since)
    let mut t = issues_head(&st.clone().unwrap_or_else(stamp), rank_flag_deck(&args[1..]));
    for (k, i) in issues.iter().enumerate() {
        if k > 0 { j.push_str(",\n"); }
        j.push_str(&rank::issue_json(i, k + 1));
        t.push_str(&rank::issue_tsv(i, k + 1));
        t.push('\n');
    }
    j.push_str("\n]}\n");
    let mut s = String::from("kind\tminor\tmajor\tcritical\n");
    for (kind, c) in &by { s.push_str(&format!("{}\t{}\t{}\t{}\n", kind, c[1], c[2], c[3])); }
    write_atomic(&dir.join("issues.json"), j.as_bytes()).unwrap_or_else(|e| die(e));
    write_atomic(&dir.join("issues.tsv"), t.as_bytes()).unwrap_or_else(|e| die(e));
    write_atomic(&dir.join("summary.tsv"), s.as_bytes()).unwrap_or_else(|e| die(e));
    eprintln!("{} findings in {} tiles -> {} issues", recs.len(), n_tiles, issues.len());
}

pub(crate) fn read_issues(dir: &Path) -> Vec<rank::Row> { issues_checked(dir).unwrap_or_else(|e| die(e)) }

/// DIR/issues.tsv's rows, an error unless it is stamped with the stamp of DIR's tiles (ranked before its tiles were
/// rescanned, or by a rank before version 4: rank again).
pub(crate) fn issues_checked(dir: &Path) -> Result<Vec<rank::Row>, String> { issues_read(dir).map(|r| r.0) }

/// DIR/issues.tsv read once and validated as above: its rows, and whether it was ranked with --deck-drop (an output
/// without the marker is flag-off), the mode taken from the same contents the rows are.
pub(crate) fn issues_read(dir: &Path) -> Result<(Vec<rank::Row>, bool), String> {
    let p = dir.join("issues.tsv");
    let text = std::fs::read_to_string(&p).map_err(|e| format!("{}: {}", p.display(), e))?;
    let first = text.lines().next().unwrap_or("");
    if !first.starts_with("#roadscan ") {
        return Err(format!("{}: no version stamp (ranked before version 4): run `roadscan rank {}` again", p.display(), dir.display()));
    }
    if let Some(tiles) = dir_version(dir)? {
        if first != tiles {
            return Err(format!("{}: ranked from tiles of another version ({}; the tiles now: {}): run `roadscan rank {}` again",
                               p.display(), first, tiles, dir.display()));
        }
    }
    let deck = text.lines().take(3).any(|l| l == "#deck_drop=1");
    Ok((text.lines().filter_map(rank::parse_issue).collect(), deck))
}

pub(crate) enum PairErr { Input(String), Mixed(String) }

/// Two rankings to compare, each read once: an input error (exit 2) first, then a refusal of a flag-on ranking against
/// a flag-off one (edge_drop and deck_drop would never match: a false regression).
pub(crate) fn issues_pair(a: &Path, b: &Path) -> Result<(Vec<rank::Row>, Vec<rank::Row>), PairErr> {
    let ((ra, da), (rb, db)) = (issues_read(a).map_err(PairErr::Input)?, issues_read(b).map_err(PairErr::Input)?);
    if da != db {
        let on = |d: bool| if d { "ranked with --deck-drop" } else { "ranked without it" };
        return Err(PairErr::Mixed(format!("{} was {} but {} was {}: edge_drop and deck_drop would never match; run `roadscan rank` again on one of them with the same --deck-drop setting",
                                          a.display(), on(da), b.display(), on(db))));
    }
    Ok((ra, rb))
}

/// issues_pair, dying on an input error (exit 2) and exiting 3 on mixed modes (compare's regression exit is 1).
pub(crate) fn pair_or_exit(a: &Path, b: &Path) -> (Vec<rank::Row>, Vec<rank::Row>) {
    match issues_pair(a, b) {
        Ok(p) => p,
        Err(PairErr::Input(e)) => die(e),
        Err(PairErr::Mixed(e)) => { eprintln!("roadscan: {}", e); std::process::exit(3) }
    }
}

pub(crate) fn scanned(dir: &Path) -> std::collections::BTreeSet<String> {
    std::fs::read_dir(dir.join("tiles")).map(|r| r.filter_map(|e| e.ok()).filter_map(|e| {
        let n = e.file_name().to_string_lossy().to_string();
        n.strip_suffix(".tsv").map(String::from)
    }).collect()).unwrap_or_default()
}

fn version_of(dir: &Path) -> String {
    std::fs::read_to_string(dir.join("scan.json")).ok().and_then(|s| s.split("\"scan_version\":").nth(1).map(|v| v.split(',').next().unwrap_or("").to_string()))
        .unwrap_or_default()
}

/// Both scan dirs' tiles of one stamp each, and the same one (dies otherwise).
fn same_versions(a: &Path, b: &Path) {
    let (va, vb) = (dir_version(a).unwrap_or_else(|e| die(e)), dir_version(b).unwrap_or_else(|e| die(e)));
    if va != vb {
        die(format!("tile versions differ ({} vs {}): scan both with one scanner", va.unwrap_or_default(), vb.unwrap_or_default()));
    }
}

fn cmd_compare(args: &[String]) {
    let (a_dir, b_dir, out) = (PathBuf::from(&args[0]), PathBuf::from(&args[1]), PathBuf::from(&args[2]));
    if version_of(&a_dir) != version_of(&b_dir) { die(format!("scan versions differ ({} vs {}): scan both with one scanner", version_of(&a_dir), version_of(&b_dir))); }
    same_versions(&a_dir, &b_dir);
    let (a, b) = pair_or_exit(&a_dir, &b_dir);
    let (ta, tb) = (scanned(&a_dir), scanned(&b_dir));
    let both = |t: &str| ta.contains(t) && tb.contains(t);
    let (pairs, summary) = rank::compare(&a, &b, &both);
    std::fs::create_dir_all(&out).unwrap_or_else(|e| die(format!("{}: {}", out.display(), e)));
    let mut j = format!("{{\"a\":{},\"b\":{},\"tiles_both\":{},\"pairs\":[\n", rank::json_str(&a_dir.to_string_lossy()),
                        rank::json_str(&b_dir.to_string_lossy()), ta.intersection(&tb).count());
    let mut bad = 0;
    let row = |r: &rank::Row| format!("{{\"rank\":{},\"kind\":{},\"severity\":{},\"lat\":{:.7},\"lon\":{:.7},\"magnitude\":{},\"cells\":{},\"mile\":{},\"tile\":{}}}",
        r.rank, rank::json_str(&r.kind), r.sev, r.lat, r.lon, rank::num(r.mag), r.n, rank::num(r.mile), rank::json_str(&r.tile));
    for (k, &(i, jb)) in pairs.iter().enumerate() {
        if k > 0 { j.push_str(",\n"); }
        let status = match (i, jb) {
            (Some(i), Some(jb)) => rank::status(&a[i], &b[jb]),
            (None, Some(_)) => "new",
            _ => "gone",
        };
        // (a lip is the part of an edge drop under 15 cm: judged by edge_drop, the real height, not by the window)
        if matches!(status, "worse" | "new") && jb.map_or(false, |jb| b[jb].sev >= 2 && b[jb].kind != "lip") { bad += 1; }
        j.push_str(&format!("{{\"status\":\"{}\",\"a\":{},\"b\":{}}}", status, i.map_or("null".into(), |i| row(&a[i])), jb.map_or("null".into(), |jb| row(&b[jb]))));
    }
    j.push_str(&format!("\n],\"regressions\":{}}}\n", bad));
    write_atomic(&out.join("compare.json"), j.as_bytes()).unwrap_or_else(|e| die(e));
    write_atomic(&out.join("compare.tsv"), format!("kind\tstatus\tminor\tmajor\tcritical\n{}", summary).as_bytes()).unwrap_or_else(|e| die(e));
    eprint!("{}", summary);
    eprintln!("{} new or worse issues of severity 2+", bad);
    if bad > 0 { std::process::exit(1); }
}

fn cmd_report(args: &[String]) {
    let scan = PathBuf::from(&args[0]);
    let opt = |f: &str| args.iter().position(|a| a == f).and_then(|i| args.get(i + 1)).cloned();
    let against = opt("--against").map(PathBuf::from);
    let st = dir_version(&scan).unwrap_or_else(|e| die(e));
    if let Some(a) = &against { same_versions(a, &scan); }
    let mut o = report::Opts { against: against.as_deref(), against_rows: Vec::new(), top: opt("--top").and_then(|v| v.parse().ok()).unwrap_or(30),
                           title: opt("--title").unwrap_or_else(|| scan.to_string_lossy().to_string()),
                           miles: opt("--miles").and_then(|v| v.parse().ok()).unwrap_or(f64::NAN),
                           px: opt("--px").and_then(|v| v.parse().ok()).unwrap_or(480).clamp(64, 2048),
                           audit: st.as_deref().map_or("", stamp_audit).to_string() };
    let ix = pack::read_index(&scan.join("index.bin")).unwrap_or_else(|e| die(e));
    let mut packs = scene::Packs::new(&ix);
    let (against_rows, rows) = match &against { Some(a) => pair_or_exit(a, &scan), None => (Vec::new(), read_issues(&scan)) };
    o.against_rows = against_rows;
    let ix0 = against.as_ref().map(|a| pack::read_index(&a.join("index.bin")).unwrap_or_else(|e| die(e)));
    let mut before = ix0.as_ref().map(scene::Packs::new);
    println!("{}", report::write(&scan, &rows, &o, &mut packs, before.as_mut()).unwrap_or_else(|e| die(e)));
}

fn cmd_tiles(args: &[String]) {
    let opt = |f: &str| args.iter().position(|a| a == f).and_then(|i| args.get(i + 1)).cloned();
    let text = std::fs::read_to_string(&args[0]).unwrap_or_else(|e| die(format!("{}: {}", args[0], e)));
    let mut lines = corridor::read_lines(&text).unwrap_or_else(|e| die(e));
    if lines.is_empty() { die("no line of two points or more".into()); }
    if let Some(c) = opt("--clip") {
        let mut w = c.split(',').map(|v| v.parse::<f64>().unwrap_or_else(|_| die(format!("--clip A,B: {}", c))));
        let (a, b) = (w.next().unwrap_or(0.0), w.next().unwrap_or(f64::INFINITY));
        lines[0] = corridor::clip(&lines[0], a, b);
        if lines[0].len() < 2 { die(format!("nothing of the route between miles {} and {}", a, b)); }
    }
    let hw: f64 = opt("--halfwidth").and_then(|v| v.parse().ok()).unwrap_or(40.0);
    write_atomic(Path::new(&args[1]), corridor::run(&lines, hw).as_bytes()).unwrap_or_else(|e| die(e));
    if let Some(r) = opt("--route-out") { write_atomic(Path::new(&r), &corridor::route_bin(&lines[0])).unwrap_or_else(|e| die(e)); }
    if let Some(r) = opt("--route-txt") {
        let s: String = lines[0].iter().map(|p| format!("{:.7},{:.7}\n", p.0, p.1)).collect();
        write_atomic(Path::new(&r), s.as_bytes()).unwrap_or_else(|e| die(e));
    }
}

fn cmd_plan(args: &[String]) {
    let ix = pack::read_index(Path::new(&args[0])).unwrap_or_else(|e| die(e));
    let num = |s: &str| s.parse::<f64>().unwrap_or_else(|_| die(format!("not a number: {}", s)));
    let (lat, lon, half) = (num(&args[1]), num(&args[2]), num(&args[3]));
    let px = num(&args[4]) as usize;
    if !(16..=4096).contains(&px) { die("PX: 16..4096".into()); }
    let marks: Vec<(f64, f64)> = args[6..].iter().filter_map(|m| { let mut w = m.split(','); Some((w.next()?.parse().ok()?, w.next()?.parse().ok()?)) }).collect();
    let mut packs = scene::Packs::new(&ix);
    let img = plan::render(&mut packs, lat, lon, half, px, &marks).unwrap_or_else(|e| die(e));
    write_atomic(Path::new(&args[5]), &img).unwrap_or_else(|e| die(e));
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let usage = "usage: roadscan scan INDEX OUTDIR [--threads N] [--tiles K,..] [--force] [--prune] | rank OUTDIR [--route R.bin] [--halfwidth M] [--deck-drop] | compare A B OUT | plan INDEX LAT LON HALF PX OUT.ppm [LAT,LON ..]";
    match args.get(1).map(String::as_str) {
        Some("scan") if args.len() >= 4 => cmd_scan(&args[2..]),
        Some("rank") if args.len() >= 3 => cmd_rank(&args[2..]),
        Some("compare") if args.len() == 5 => cmd_compare(&args[2..]),
        Some("plan") if args.len() >= 8 => cmd_plan(&args[2..]),
        Some("tiles") if args.len() >= 4 => cmd_tiles(&args[2..]),
        Some("report") if args.len() >= 3 => cmd_report(&args[2..]),
        Some("version") => println!("{} {}", SCAN_VERSION, roadsys::audit::AUDIT_VERSION),
        _ => { eprintln!("{}", usage); std::process::exit(2); }
    }
}

#[cfg(test)]
mod tests {
    //! A synthetic corridor written in the export's format: two tiles side by side in two frames 0.2 m apart, flat
    //! ground at z 10 with a 1 m tall deck (a ramp up, a flat top and a 0.2 m step down at its far end) on a two-lane
    //! road along x, a hole in the terrain, and a hump. The scan must place each defect once, at the right tile.
    use super::*;
    use roadsys::audit::{FLAG_DECK_TOP, KIND_DECK, KIND_ROAD};

    #[test]
    fn scan_flags_by_position() {
        let v = |a: &[&str]| a.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        // an OUTDIR named --prune is args[1], never part of the flags
        let args = v(&["idx.bin", "--prune", "--threads", "3"]);
        assert!(!scan_flags(&args[2..]).prune);
        assert_eq!(scan_flags(&args[2..]).threads.as_deref(), Some("3"));
        // a value after --tiles / --threads is a value, not a flag
        let f = scan_flags(&v(&["--tiles", "--prune", "--threads", "--force"]));
        assert_eq!(f, ScanFlags { threads: Some("--force".into()), tiles: Some("--prune".into()), force: false, prune: false });
        // real flags anywhere after OUTDIR
        let f = scan_flags(&v(&["--force", "--tiles", "a,b", "--prune"]));
        assert_eq!(f, ScanFlags { threads: None, tiles: Some("a,b".into()), force: true, prune: true });
    }

    fn put_str(b: &mut Vec<u8>, s: &str) { b.extend((s.len() as u16).to_le_bytes()); b.extend(s.as_bytes()); }
    fn put_f(b: &mut Vec<u8>, v: f64) { b.extend(v.to_le_bytes()); }

    struct T { key: &'static str, x0: f64, tris: Vec<(u8, u8, bool, [[f64; 3]; 3])>, hole: Option<(i64, i64)>, hump: f64 }

    fn quad_tris(x0: f64, x1: f64, y0: f64, y1: f64, z0: f64, z1: f64) -> Vec<[[f64; 3]; 3]> {
        vec![[[x0, y0, z0], [x1, y0, z1], [x1, y1, z1]], [[x0, y0, z0], [x1, y1, z1], [x0, y1, z0]]]
    }

    fn pack_of(t: &T, offset: f64) -> Vec<u8> {
        let mut b = b"RSCANPK1".to_vec();
        put_f(&mut b, 0.0); put_f(&mut b, 0.0);
        b.extend(1u32.to_le_bytes());
        put_str(&mut b, t.key);
        // the tile 100 x 40 m from x0, in a frame shifted by offset along x
        for (x, y) in [(t.x0, -20.0), (t.x0 + 100.0, -20.0), (t.x0 + 100.0, 20.0), (t.x0, 20.0)] { put_f(&mut b, x - offset); put_f(&mut b, y); }
        let n = 160usize;
        let (ox, oy) = ((t.x0 - offset) as i64 - 30, -80i64);
        b.extend((n as u32).to_le_bytes()); b.extend(ox.to_le_bytes()); b.extend(oy.to_le_bytes());
        for j in 0..n { for i in 0..n {
            let x = (ox + i as i64) as f64 + offset;
            let _ = j;
            let hump = if t.hump > 0.0 && (x - t.hump).abs() < 4.0 { 0.4 * (1.0 - (x - t.hump).abs() / 4.0) } else { 0.0 };
            b.extend((10.0f32 + hump as f32).to_le_bytes());
        } }
        for j in 0..n { for i in 0..n {
            let h = t.hole.map_or(false, |(hx, hy)| (ox + i as i64 - (hx - offset as i64)).abs() <= 1 && (oy + j as i64 - hy).abs() <= 1);
            b.push(h as u8);
        } }
        for _ in 0..n * n { b.push(1); }
        let org = [t.x0 - offset, 0.0, 10.0];
        for v in org { put_f(&mut b, v); }
        b.extend((t.tris.len() as u32).to_le_bytes());
        for (kind, flags, coll, p) in &t.tris {
            b.push(*kind); b.push(*coll as u8); b.extend(1u32.to_le_bytes()); b.push(*flags);
            for v in p { for (c, x) in [v[0] - offset, v[1], v[2]].iter().enumerate() { b.extend(((x - org[c]) as f32).to_le_bytes()); } }
        }
        // one two-lane ground line along y = 0 and the deck's bridge line
        b.extend(2u32.to_le_bytes());
        for (id, level, xa, xb) in [("w1", 0u8, -200.0, 400.0), ("w2", 1u8, 120.0, 150.0)] {
            put_str(&mut b, id); b.push(level); put_f(&mut b, 8.0); put_f(&mut b, 7.0); b.push(2); b.push(0); b.push(1);
            put_str(&mut b, "primary"); b.extend(2u32.to_le_bytes());
            put_f(&mut b, xa - offset); put_f(&mut b, 0.0); put_f(&mut b, xb - offset); put_f(&mut b, 0.0);
        }
        b
    }

    #[test]
    fn tiles_are_stamped_and_a_dir_of_mixed_or_unstamped_tiles_is_refused() {
        let dir = std::env::temp_dir().join(format!("roadscan-stamp-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("tiles")).unwrap();
        assert_eq!(dir_version(&dir), Ok(None));
        let cur = stamp();
        assert_eq!(cur, format!("#roadscan scan_version={} audit_version=10", SCAN_VERSION));
        assert_eq!(stamp_audit(&cur), "10");
        let rec = "LIP\t40.1\t-75.1\t10.000\t25.0000\t1\t3\t0\tw1\tprimary\tg17_10_20";
        let w = |name: &str, first: &str| std::fs::write(dir.join("tiles").join(name), format!("{}{}\n{}\n", first, rank::HEADER, rec)).unwrap();
        w("a.tsv", &format!("{}\n", cur));
        w("b.tsv", &format!("{}\n", cur));
        assert_eq!(dir_version(&dir), Ok(Some(cur.clone())));
        assert_eq!(tile_stamp(&dir.join("tiles").join("a.tsv")), Some(cur.clone()));
        // the stamp and the header are no records: the tile's one finding only
        assert_eq!(read_tiles(&dir).len(), 2);
        // a legacy tile (no stamp), or one of another version: refused
        w("c.tsv", "");
        assert_eq!(tile_stamp(&dir.join("tiles").join("c.tsv")), None);
        assert!(dir_version(&dir).unwrap_err().contains("without a version stamp"));
        w("c.tsv", "#roadscan scan_version=3 audit_version=9\n");
        assert!(dir_version(&dir).unwrap_err().contains("mixed versions"));
        assert_eq!(tile_stamp(&dir.join("tiles").join("missing.tsv")), None);
        // a tile not in the index (an earlier index's) is removed by the next scan, with its other outputs
        std::fs::write(dir.join("tiles").join("c.audit.json"), "{}").unwrap();
        std::fs::write(dir.join("tiles").join("d.err"), "x").unwrap();
        let keys: std::collections::BTreeSet<&str> = ["a", "b"].into_iter().collect();
        // (a wrong INDEX: most stamped tiles not in it: refused, nothing removed, unless --prune)
        let wrong: std::collections::BTreeSet<&str> = ["z"].into_iter().collect();
        assert!(prune_unindexed(&dir, &wrong, false).unwrap_err().contains("--prune"));
        assert!(dir.join("tiles").join("a.tsv").exists() && dir.join("tiles").join("c.audit.json").exists());
        // a write_atomic leftover is removed once over a day old, not before
        let (old, new) = (dir.join("tiles").join("x.tmp123"), dir.join("tiles").join("y.tmp124"));
        std::fs::write(&old, "x").unwrap();
        std::fs::write(&new, "x").unwrap();
        std::fs::File::options().write(true).open(&old).unwrap()
            .set_modified(std::time::SystemTime::now() - std::time::Duration::from_secs(2 * 86400)).unwrap();
        assert_eq!(prune_unindexed(&dir, &keys, false), Ok(vec!["c".to_string(), "d".to_string()]));
        assert!(!old.exists() && new.exists());
        std::fs::remove_file(&new).unwrap();
        assert_eq!(dir_version(&dir), Ok(Some(cur.clone())));
        assert!(dir.join("tiles").join("a.tsv").exists() && !dir.join("tiles").join("c.audit.json").exists());
        // issues.tsv: refused unstamped, or stamped by tiles of another version; read when its stamp is the tiles'
        let row = "1\tlip\t2\t1.0\t40.1\t-75.1\t25.0\t1\t0\tprimary\tw1\tg17_10_20\tnan\t1\t0";
        let wi = |first: &str| std::fs::write(dir.join("issues.tsv"), format!("{}{}\n{}\n", first, rank::ISSUE_HEADER, row)).unwrap();
        wi("");
        assert!(issues_checked(&dir).unwrap_err().contains("no version stamp"));
        wi("#roadscan scan_version=3 audit_version=9\n");
        assert!(issues_checked(&dir).unwrap_err().contains("another version"));
        wi(&format!("{}\n", cur));
        assert_eq!(issues_checked(&dir).unwrap().len(), 1);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rank_mode_marker_and_compare_refusal() {
        let s = |v: &[&str]| v.iter().map(|x| x.to_string()).collect::<Vec<_>>();
        assert!(rank_flag_deck(&s(&["--deck-drop"])));
        assert!(rank_flag_deck(&s(&["--halfwidth", "30", "--deck-drop"])));
        assert!(!rank_flag_deck(&s(&["--route", "--deck-drop"])), "a route file named like the flag is not the flag");
        assert!(!rank_flag_deck(&s(&["--halfwidth", "--deck-drop"])));
        assert!(!rank_flag_deck(&s(&[])));
        let cur = stamp();
        // (flag off: byte-identical to the legacy head; flag on: a marker line between the stamp and the header)
        assert_eq!(issues_head(&cur, false), format!("{}\n{}\n", cur, rank::ISSUE_HEADER));
        assert_eq!(issues_head(&cur, true), format!("{}\n#deck_drop=1\n{}\n", cur, rank::ISSUE_HEADER));
        let base = std::env::temp_dir().join(format!("roadscan-mode-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let mk = |n: &str, head: String| { let d = base.join(n); std::fs::create_dir_all(&d).unwrap(); std::fs::write(d.join("issues.tsv"), head).unwrap(); d };
        let (legacy1, legacy2) = (mk("l1", issues_head(&cur, false)), mk("l2", issues_head(&cur, false)));
        let (on1, on2) = (mk("o1", issues_head(&cur, true)), mk("o2", issues_head(&cur, true)));
        let ok = |a: &Path, b: &Path| issues_pair(a, b).is_ok();
        assert!(ok(&legacy1, &legacy2) && ok(&on1, &on2));
        assert!(issues_read(&on1).unwrap().1 && !issues_read(&legacy1).unwrap().1);
        // (a missing partner is the input error, not a mode mismatch, in either order)
        let gone = base.join("gone");
        for (a, b) in [(&on1, &gone), (&gone, &on1), (&legacy1, &gone)] {
            assert!(matches!(issues_pair(a, b), Err(PairErr::Input(_))));
        }
        for (a, b) in [(&on1, &legacy1), (&legacy1, &on1)] {
            let e = match issues_pair(a, b) { Err(PairErr::Mixed(e)) => e, _ => panic!("mixed modes must be refused") };
            assert!(e.contains("--deck-drop") && e.contains("rank"), "{}", e);
        }
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn synthetic_corridor() {
        let dir = std::env::temp_dir().join(format!("roadscan-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let skin = |x0: f64, x1: f64| -> Vec<(u8, u8, bool, [[f64; 3]; 3])> {
            quad_tris(x0, x1, -4.0, 4.0, 10.01, 10.01).into_iter().map(|p| (KIND_ROAD, 0, false, p)).collect()
        };
        let mut a = T { key: "g17_10_20", x0: 0.0, tris: skin(0.0, 100.0), hole: Some((40, 0)), hump: 70.0 };
        // tile b: a deck from x 120 to 150 at z 10.0 -> 11 (ramp 120..130), flat, ending 0.2 m over the ground at 150
        let mut b = T { key: "g17_11_20", x0: 100.0, tris: skin(100.0, 200.0), hole: None, hump: 0.0 };
        for p in quad_tris(120.0, 130.0, -4.0, 4.0, 10.0, 10.2).into_iter().chain(quad_tris(130.0, 150.0, -4.0, 4.0, 10.2, 10.2)) {
            b.tris.push((KIND_DECK, FLAG_DECK_TOP, true, p));
        }
        a.tris.shrink_to_fit();
        let (pa, pb) = (pack_of(&a, 0.0), pack_of(&b, 0.2));
        std::fs::write(dir.join("a.pack"), pa).unwrap();
        std::fs::write(dir.join("b.pack"), pb).unwrap();
        // the index: b's frame is a's shifted 0.2 m along x (placements both ways)
        let mut ix = b"RSCANIX1".to_vec();
        ix.extend(2u32.to_le_bytes());
        for p in ["a.pack", "b.pack"] { put_str(&mut ix, p); put_f(&mut ix, 0.0); put_f(&mut ix, 0.0); }
        ix.extend(2u32.to_le_bytes());
        let m = 1.0 / 111320.0;
        for (k, key, off) in [(0u32, "g17_10_20", 0.0), (1, "g17_11_20", 0.2)] {
            put_str(&mut ix, key); ix.extend(k.to_le_bytes()); ix.extend(0u32.to_le_bytes());
            for v in [40.0, 0.0, m, -75.0, m * 1.3, 0.0] { put_f(&mut ix, v + if v == -75.0 { off * m * 1.3 } else { 0.0 }); }
        }
        ix.extend(2u32.to_le_bytes());
        for (s, d, tx) in [(0u32, 1u32, -0.2), (1, 0, 0.2)] {
            ix.extend(s.to_le_bytes()); ix.extend(d.to_le_bytes());
            for v in [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, tx, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] { put_f(&mut ix, v); }
        }
        std::fs::write(dir.join("index.bin"), ix).unwrap();
        let index = pack::read_index(&dir.join("index.bin")).unwrap();
        let mut packs = scene::Packs::new(&index);
        let (ta, _) = scan_tile(&mut packs, 0).unwrap();
        let (tb, _) = scan_tile(&mut packs, 1).unwrap();
        let recs: Vec<rank::Rec> = ta.lines().chain(tb.lines()).filter_map(rank::parse_rec).collect();
        let issues = rank::rank(&recs, None, 40.0);
        let kinds: Vec<(&str, &str)> = issues.iter().map(|i| (i.kind, i.tile.as_str())).collect();
        // the hole in tile a; the hump (a crest at 50 mph) in tile a; the deck's 0.2 m end step in tile b
        assert!(kinds.contains(&("hole", "g17_10_20")), "{:?}", kinds);
        assert!(kinds.iter().any(|k| (k.0 == "crest" || k.0 == "dip") && k.1 == "g17_10_20"), "{:?}", kinds);
        let ends: Vec<&rank::Issue> = issues.iter().filter(|i| i.kind == "deck_end_step").collect();
        assert!(!ends.is_empty(), "{:?}", kinds);
        assert!(ends.iter().all(|i| i.tile == "g17_11_20" && (i.mag.abs() - 0.2).abs() < 0.03), "{:?}", ends);
        // nothing at the seam between the two frames (0.2 m apart, placed): no steps or holes near x = 100
        assert!(!recs.iter().any(|r| (r.code == "BSTEP" || r.code == "HOLE") && ((r.lon + 75.0) / (m * 1.3) - 100.0).abs() < 3.0), "{:?}", recs);
        // the same output twice (the scan is a pure function of its inputs)
        let mut packs2 = scene::Packs::new(&index);
        assert_eq!(scan_tile(&mut packs2, 1).unwrap().0, tb);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
