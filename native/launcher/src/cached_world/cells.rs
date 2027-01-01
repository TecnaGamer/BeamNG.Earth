//! The developer option BNGEARTH_FETCH_CELLS: this server looks for the map
//! cells that the project publishes, as the Python server does. It finds their
//! build and fetches those around each new block into the cache. The Python
//! worker (BNGEARTH_JOB_WORKER) builds its blocks from them and waits for those
//! that it needs. Nothing else in this server uses them yet.
use super::{elevation::Mode, invalid, layout};
use earth_world::{server_flags::Value, startup::Plan};
use earth_world_host::{
    cells::{
        fetch::{Cells, Ticket, COVER_URL},
        index::{Index, Tags},
        near,
        source::{Build, Source},
        supply::{ForJobs, Patience},
        switch::{self, Env},
    },
    elevation::fetch::Transport,
    world::first_pool::Watch,
};
use std::{
    collections::{BTreeMap, VecDeque},
    ffi::OsString,
    io,
    path::Path,
    sync::Arc,
    time::Duration,
};

const OPTION: &str = "BNGEARTH_FETCH_CELLS";
/// The Overture release of this version of the app (overturepick.RELEASE).
const OVERTURE: &str = env!("EARTH_OVERTURE_RELEASE");
/// overturepick.SWITCH_URL.
const SWITCH: &str = "https://raw.githubusercontent.com/TecnaGamer/BeamNG.Earth-data/main/cdn.json";
pub(super) const TILES: &str = "https://tiles.tgforever.net";
/// Another address of the ground cover, for tests.
const COVER: &str = "BNGEARTH_WORLDCOVER_URL";
/// The project's weekly data, and the folder of the road tags in it
/// (pagesdata.PAGES, osmtagshards.BASE).
const PAGES: &str = "https://tecnagamer.github.io/BeamNG.Earth-data";
const TAGS: &str = "BNE_OSMTAGS_BASE";
/// To connect, and for each read. The start waits less for the small files.
const PATIENCE: Duration = Duration::from_secs(15);

pub(super) fn mode(plan: &Plan, get: impl Fn(&str) -> Option<OsString>) -> io::Result<Mode> {
    let Some(value) = get(OPTION).filter(|v| !v.is_empty() && v != "0") else {
        return Ok(Mode::Off);
    };
    if value != "1" {
        return Err(invalid(&format!("{OPTION} must be 1 or 0")));
    } else if !cfg!(feature = "elevation-http") {
        let why = format!("{OPTION} needs a build with elevation-http");
        return Err(invalid(&why));
    }
    let offline = matches!(plan.get("--offline"), Some(Value::Boolean(true)));
    Ok(if offline { Mode::Disk } else { Mode::Download })
}

type Host = (String, Arc<dyn Transport>);
type Way = Option<Host>;

/// Blocks of one player whose cells are still wanted: as many as can be built.
const BLOCKS: usize = 3;

/// Fetches the cells around each new block. Nobody waits for them.
pub(super) struct Ahead {
    cells: Cells,
    tags: Option<Cells>,
    worker: Option<Arc<ForJobs>>,
    /// By connection, the newest last.
    tickets: BTreeMap<u64, VecDeque<(Ticket, Option<Ticket>)>>,
}

impl Ahead {
    /// `worker`: whom they are for, if anybody.
    pub(super) fn new(cells: Cells, worker: Option<Arc<ForJobs>>) -> Self {
        Self {
            cells,
            tags: None,
            worker,
            tickets: BTreeMap::new(),
        }
    }

    /// And the road tags around the block.
    pub(super) fn and_tags(mut self, tags: Option<Cells>) -> Self {
        self.tags = tags;
        self
    }
}

impl Watch for Ahead {
    fn begins(&mut self, connection: u64, outline: &[(f64, f64)]) {
        if self.worker.as_ref().is_some_and(|w| w.refused()) {
            return;
        }
        let own = self.tickets.entry(connection).or_default();
        let cells = near::around(outline);
        let taken = !self.worker.as_ref().is_some_and(|w| w.no_tags());
        let tags = (self.tags.as_ref().filter(|_| taken)).map(|t| t.ahead(&near::tags(&cells)));
        own.push_back((self.cells.ahead(&cells), tags));
        if own.len() > BLOCKS {
            own.pop_front();
        }
    }

    fn leaves(&mut self, connection: u64) {
        self.tickets.remove(&connection);
    }
}

/// The worker reads the build and the releases that were chosen here, whatever
/// the environment says: all four or none.
fn for_worker(build: Option<(&str, &str, &str)>, asks: bool) -> Vec<(&'static str, String)> {
    let mut out = match build {
        None => vec![("BNE_V2_CIP", "off")],
        Some((overture, name, elevation)) => vec![
            ("BNE_V2_CIP", "on"),
            ("BNE_V2_CIP_BUILD", name),
            ("BNGE_OVERTURE_RELEASE", overture),
            ("BNGE_DEM_CDN", elevation),
        ],
    };
    // With --offline nothing would come: a block has what is on disk.
    out.push(("BNGEARTH_ASK_CELLS", if asks { "1" } else { "0" }));
    let own = |(name, value): (_, &str)| (name, value.to_owned());
    out.into_iter().map(own).collect()
}

/// What the session keeps from one reading of the switch file.
pub(super) struct Start {
    /// The release of the elevation packs. None: not looked at here.
    elevation: Option<String>,
    build: Option<Build>,
    /// The tile host, if it may be asked.
    tiles: Way,
    /// For the log.
    pub notes: Vec<String>,
}

impl Start {
    /// For the worker's environment, in place of what is there.
    pub(super) fn worker(&self, mode: Mode) -> Vec<(&'static str, String)> {
        if mode == Mode::Off {
            return Vec::new();
        }
        let build = self.build.as_ref().zip(self.elevation.as_deref());
        let build = build.map(|(b, elevation)| (&*b.overture, &*b.name, elevation));
        for_worker(build, build.is_some() && self.tiles.is_some())
    }

    /// The environment, with the release that was chosen here. A later answer
    /// may replace the switch file while the server starts.
    pub(super) fn pinned<'a>(
        &'a self,
        env: impl Fn(&str) -> Option<OsString> + 'a,
    ) -> impl Fn(&str) -> Option<OsString> + 'a {
        move |key| match &self.elevation {
            Some(release) if key == "BNGE_DEM_CDN" => Some(release.into()),
            _ => env(key),
        }
    }
}

/// And where the files are that no build has.
pub(super) struct Begun {
    start: Start,
    /// The host of the second archives and their indexes, if this session reads them.
    second: Option<(Host, Vec<(&'static str, Index)>)>,
    /// The host of the ground cover, if it may be asked.
    cover: Way,
    /// The road tags and the way to their files, if this session reads them.
    tags: Option<(Tags, Arc<dyn Transport>)>,
}

impl std::ops::Deref for Begun {
    type Target = Start;
    fn deref(&self) -> &Start {
        &self.start
    }
}

impl Begun {
    /// For the worker's environment, in place of what is there.
    pub(super) fn worker(&self, mode: Mode) -> Vec<(&'static str, String)> {
        let mut out = self.start.worker(mode);
        // A worker that does not ask finds what it has on disk by itself.
        if self.start.build.is_some() && self.start.tiles.is_some() {
            let second = self.second.as_ref().map_or("off", |((base, _), _)| base);
            out.push(("BNGE_BNWT_URL", second.to_owned()));
            // It asks only if it reads the same build.
            if let Some((tags, _)) = &self.tags {
                out.push(("BNGEARTH_ASK_TAGS", tags.built.clone()));
            }
        }
        out
    }

    /// The downloads. None: no cells, or no request.
    pub(super) fn fetch(self, cache: &Path) -> Option<Downloads> {
        let ((base, way), build) = (self.start.tiles?, self.start.build?);
        let second = self.second.map(|((base, way), indexes)| {
            Cells::second(cache, &build.overture, indexes, (&base, way))
        });
        Some(Downloads {
            second: second.unwrap_or_default(),
            cover: (self.cover).map(|(base, way)| Cells::cover(cache, (&base, way))),
            tags: (self.tags)
                .map(|(tags, way)| (tags.built.clone(), Cells::tags(cache, tags, way))),
            build: build.name.clone(),
            cells: Cells::new(cache, build, Some((&base, way))),
        })
    }
}

/// All that this server downloads for the map.
pub(super) struct Downloads {
    pub cells: Cells,
    build: String,
    second: Vec<(&'static str, Cells)>,
    cover: Option<Cells>,
    /// Of this build.
    pub tags: Option<(String, Cells)>,
}

impl Downloads {
    /// For the worker: it asks for all of them.
    pub(super) fn supply(&self) -> ForJobs {
        let (cells, build) = (self.cells.clone(), self.build.clone());
        let jobs = ForJobs::new(cells, build, Patience::default());
        let jobs = jobs.and_second(self.second.clone());
        let jobs = match &self.cover {
            Some(cover) => jobs.and_cover(cover.clone()),
            None => jobs,
        };
        match &self.tags {
            Some((built, tags)) => jobs.and_tags(built.clone(), tags.clone()),
            None => jobs,
        }
    }

    pub(super) fn stop(&self) {
        self.cells.stop();
        self.second.iter().for_each(|(_, cells)| cells.stop());
        let tags = self.tags.iter().map(|(_, tags)| tags);
        self.cover.iter().chain(tags).for_each(Cells::stop);
    }
}

/// `connect` makes the way to an address, or says what is wrong with it.
pub(super) fn open(
    cache: &Path,
    [cells, elevation]: [Mode; 2],
    env: impl Fn(&str) -> Option<OsString>,
    connect: impl Fn(&str, &str, Duration) -> io::Result<(String, Arc<dyn Transport>)>,
) -> io::Result<Begun> {
    let start = Start {
        elevation: None,
        build: None,
        tiles: None,
        notes: Vec::new(),
    };
    let mut begun = Begun {
        start,
        second: None,
        cover: None,
        tags: None,
    };
    let start = &mut begun.start;
    let pinned = env("BNGE_DEM_CDN").is_some();
    if cells == Mode::Off && (elevation != Mode::Download || pinned) {
        return Ok(begun);
    }
    let text = |key: &str| {
        let value = env(key).unwrap_or_default().into_string();
        value.map_err(|_| invalid(key))
    };
    let way = |wanted, key: &str, own: &str| -> io::Result<Way> {
        let set = text(key)?;
        let base = if set.trim().is_empty() {
            own
        } else {
            set.trim()
        };
        let way = || connect(key, base, PATIENCE).map(|(_, way)| (base.to_owned(), way));
        Some(()).filter(|()| wanted).map(|()| way()).transpose()
    };
    let download = cells == Mode::Download;
    let switch = way(
        download || elevation == Mode::Download,
        "BNGE_CDN_SWITCH",
        SWITCH,
    )?;
    let host = text("BNGE_CDN_BASE")?;
    let host = if host.is_empty() { TILES } else { &host };
    start.tiles = way(download, "BNE_V2_CIP_URL", host)?;
    let mut source = Source::new(cache, switch, start.tiles.clone());
    let switch = source.switch();
    let release = match layout::release_of(|| Some(switch.clone()), &env) {
        Ok(release) => release,
        Err(e) if elevation == Mode::Download => {
            // The log has not begun: say here why the file is missing.
            let why = source.notes().into_iter().map(|n| format!("; {n}"));
            return Err(invalid(&format!("{e}{}", why.collect::<String>())));
        }
        // The session may have its elevation from elsewhere.
        Err(_) => {
            start.notes = source.notes();
            let why = "no elevation release is known";
            start.notes.push(format!("map cells: not used: {why}"));
            return Ok(begun);
        }
    };
    if cells != Mode::Off {
        let pin = text("BNGE_OVERTURE_RELEASE")?;
        let overture = switch::overture(Some(&pin), &switch, OVERTURE);
        let (on, by_hand) = (text("BNE_V2_CIP")?, text("BNE_V2_CIP_BUILD")?);
        let set = Env {
            on: &on,
            build: &by_hand,
        };
        let build = source.build(
            set,
            &switch,
            overture,
            &release,
            &layout::namespace(&release),
        );
        start.notes.push(match &build {
            Ok(b) => {
                let parts = b.index.parts().len();
                format!(
                    "map cells: Overture {}, build {}, {parts} parts",
                    b.overture, b.name
                )
            }
            Err(why) => {
                let reads = format!("this server reads Overture {overture}, elevation {release}");
                format!("map cells: not used: {why} ({reads})")
            }
        });
        start.build = build.ok();
        // Only for a worker that asks: nothing else reads them yet.
        let worker = env("BNGEARTH_JOB_WORKER").is_some_and(|set| !set.is_empty());
        if start.build.is_some() && download && worker {
            let by_hand = text("BNGE_BNWT_URL")?;
            if switch::second(&by_hand, &switch, overture) {
                let way = way(true, "BNGE_BNWT_URL", host)?.expect("wanted");
                match source.second(Some(&way), overture) {
                    Ok(indexes) => begun.second = Some((way, indexes)),
                    Err(why) => start
                        .notes
                        .push(format!("map cells: no second archives: {why}")),
                }
            }
            begun.cover = way(true, COVER, COVER_URL)?;
            let off = |key: &str| text(key).map(|set| set == "off");
            if !off("BNE_OSMTAGS_SHARDS")? && !off("BNE_RAILTAGS")? {
                let pages = text("BNE_DATA_PAGES")?;
                let set = text(TAGS)?;
                let (name, base) = match (set.trim(), &*pages) {
                    ("", "") => (TAGS, format!("{PAGES}/osmtags")),
                    ("", pages) => ("BNE_DATA_PAGES", format!("{pages}/osmtags")),
                    (set, _) => (TAGS, set.to_owned()),
                };
                let host = (base.clone(), connect(name, &base, PATIENCE)?.1);
                let tags = source.tags(&host).and_then(|tags| {
                    // The manifest names the host of its files.
                    let way = connect("the address in their manifest", &tags.url, PATIENCE);
                    let way = way.map_err(|e| e.to_string())?;
                    Ok((tags, way.1))
                });
                start.notes.push(match &tags {
                    Ok((tags, _)) => format!("map cells: road tags of {}", tags.built),
                    Err(why) => format!("map cells: no road tags: {why}"),
                });
                begun.tags = tags.ok();
            }
        }
    }
    start.notes.splice(..0, source.notes());
    start.elevation = Some(release);
    Ok(begun)
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_world_host::{
        cells::index::{Index, Wanted},
        elevation::fetch::{Answer, Lost},
    };
    use serde_json::json;
    use std::{collections::BTreeMap, fs, path::PathBuf, sync::Mutex};

    #[test]
    fn the_addresses_are_pythons() {
        // A Windows checkout ends its lines with \r\n.
        let pick = include_str!("../../../../server/overturepick.py").replace("\r\n", "\n");
        assert!(pick.contains(&format!("\"{SWITCH}\")\n")));
        assert!(pick.contains(&format!("\nRELEASE = \"{OVERTURE}\"\n")));
        assert!(switch::overture_ok(OVERTURE));
        let pages = include_str!("../../../../server/pagesdata.py");
        assert!(pages.contains(&format!("\"{PAGES}\")")));
        let imagery = include_str!("../../../../server/imagery.py");
        assert!(imagery.contains(&format!("\"{TILES}\"")));
    }

    /// Answers by address; every other one is not there.
    #[derive(Default)]
    struct Web {
        files: BTreeMap<String, String>,
        asked: Mutex<Vec<String>>,
    }
    impl Transport for Web {
        fn get(&self, url: &str, _: usize) -> Result<Answer, Lost> {
            self.asked.lock().unwrap().push(url.to_owned());
            let body = self.files.get(url);
            Ok(Answer {
                status: if body.is_some() { 200 } else { 404 },
                retry_after: None,
                content_type: String::new(),
                body: body.cloned().unwrap_or_default().into_bytes(),
            })
        }
    }

    struct Temp(PathBuf);
    impl Temp {
        fn new(name: &str) -> Self {
            let name = format!("earth-cells-{name}-{}", std::process::id());
            let dir = std::env::temp_dir().join(name);
            let _ = fs::remove_dir_all(&dir); // of an older run
            fs::create_dir(&dir).unwrap();
            Self(dir)
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    /// The release for the elevation, the notes and the addresses asked for.
    fn start(
        temp: &Temp,
        modes: [Mode; 2],
        env: &[(&str, &str)],
        files: &[(&str, serde_json::Value)],
    ) -> io::Result<(Option<OsString>, String, Vec<String>)> {
        let files = files.iter().map(|(u, v)| ((*u).to_owned(), v.to_string()));
        let web = Arc::new(Web {
            files: files.collect(),
            ..Web::default()
        });
        let get = |key: &str| {
            let set = env.iter().find(|(name, _)| *name == key)?;
            Some(set.1.into())
        };
        let connect = |_: &str, base: &str, _| Ok((base.to_owned(), web.clone() as _));
        let start = open(&temp.0, modes, get, connect)?;
        let release = start.pinned(get)("BNGE_DEM_CDN");
        assert!(start.pinned(get)("OTHER").is_none());
        let asked = std::mem::take(&mut *web.asked.lock().unwrap());
        Ok((release, start.notes.join("|"), asked))
    }

    const RELEASE: &str = "2026-12-16.0";
    const BUILD: &str = "201352aeb0de6437";

    fn index() -> serde_json::Value {
        let inputs = include_str!("../../../earthfast/world-host/src/cells/tests/inputs.json");
        let inputs: serde_json::Value = serde_json::from_str(inputs).unwrap();
        json!({
            "format": "cip", "version": 1, "archive": "cells", "release": RELEASE,
            "build": BUILD, "inputs": inputs, "coverage": [[0, 0, 16383, 16383]],
            "parts": [{"file": "a.pmtiles", "bytes": 200, "first": 89478485, "last": 357913940}],
        })
    }

    /// Cells without a way to their host.
    fn cells(temp: &Temp) -> Cells {
        let (release, build, doc) = (RELEASE, BUILD, index());
        let want = Wanted {
            overture: release,
            build,
            elevation: "0.0.13",
            namespace: "f858b3afb604ec39",
        };
        let index = Index::read(doc.to_string().as_bytes(), &want).unwrap();
        let (overture, name) = (release.into(), build.into());
        let build = Build {
            overture,
            name,
            index,
        };
        Cells::new(&temp.0, build, None)
    }

    #[test]
    fn the_cells_of_a_players_last_three_blocks_are_wanted() {
        let temp = Temp::new("ahead");
        let mut ahead = Ahead::new(cells(&temp), None);
        for block in 1..=5 {
            ahead.begins(7, &[(49.3771, 10.1786)]);
            assert_eq!(ahead.tickets[&7].len(), block.min(BLOCKS));
        }
        ahead.begins(8, &[(49.3771, 10.1786)]);
        ahead.leaves(7);
        assert_eq!(ahead.tickets.keys().collect::<Vec<_>>(), [&8]);
        ahead.leaves(9);
    }

    #[test]
    fn the_worker_reads_what_was_chosen_here_or_no_cells() {
        let names = |v: Vec<(&'static str, String)>| {
            let pairs: Vec<_> = v.iter().map(|(k, v)| format!("{k}={v}")).collect();
            pairs.join(" ")
        };
        let build = Some(("2026-12-16.0", "201352aeb0de6437", "0.0.13"));
        let on = "BNE_V2_CIP=on BNE_V2_CIP_BUILD=201352aeb0de6437 \
                  BNGE_OVERTURE_RELEASE=2026-12-16.0 BNGE_DEM_CDN=0.0.13 BNGEARTH_ASK_CELLS=";
        assert_eq!(names(for_worker(build, true)), format!("{on}1"));
        assert_eq!(names(for_worker(build, false)), format!("{on}0"));
        let off = "BNE_V2_CIP=off BNGEARTH_ASK_CELLS=0";
        assert_eq!(names(for_worker(None, false)), off);
        // A start that has found no build, and one without the option.
        let start = Start {
            elevation: Some("0.0.13".into()),
            build: None,
            tiles: None,
            notes: Vec::new(),
        };
        assert_eq!(names(start.worker(Mode::Download)), off);
        assert!(start.worker(Mode::Off).is_empty());
    }

    #[test]
    fn the_option_is_one_or_nothing() {
        let mode = |flags: &[&str], value: Option<&str>| {
            let flags: Vec<_> = flags.iter().map(Into::into).collect();
            let plan =
                earth_world::startup::Settings::read(Path::new(""), None, |_| None).resolve(&flags);
            mode(&plan.unwrap(), |key| {
                assert_eq!(key, OPTION);
                value.map(Into::into)
            })
        };
        for off in [None, Some(""), Some("0")] {
            assert_eq!(mode(&[], off).unwrap(), Mode::Off);
        }
        for wrong in ["2", "yes", " 1"] {
            assert!(mode(&[], Some(wrong)).is_err());
        }
        if cfg!(feature = "elevation-http") {
            assert_eq!(mode(&[], Some("1")).unwrap(), Mode::Download);
            assert_eq!(mode(&["--offline"], Some("1")).unwrap(), Mode::Disk);
        } else {
            assert!(mode(&[], Some("1")).is_err());
        }
    }

    const BOTH: [Mode; 2] = [Mode::Download; 2];
    const HILLS: [Mode; 2] = [Mode::Off, Mode::Download];

    #[test]
    fn without_the_options_nothing_is_read() {
        let temp = Temp::new("off");
        for modes in [[Mode::Off, Mode::Off], [Mode::Off, Mode::Disk]] {
            let got = start(&temp, modes, &[], &[]).unwrap();
            assert_eq!(got, (None, String::new(), vec![]));
        }
        // A release by hand needs no switch file.
        let pin = [("BNGE_DEM_CDN", "0.0.12")];
        let got = start(&temp, HILLS, &pin, &[]).unwrap();
        assert_eq!(got, (Some("0.0.12".into()), String::new(), vec![]));
        assert_eq!(fs::read_dir(&temp.0).unwrap().count(), 0);
    }

    #[test]
    fn a_fresh_cache_gets_its_elevation_release_from_the_switch_file() {
        let temp = Temp::new("fresh");
        let doc = json!({"dem": {"bngmt": {"enabled": true, "release": "0.0.13"}}});
        let missing = start(&temp, HILLS, &[], &[]).unwrap_err().to_string();
        assert!(missing.contains("no cached pack release"), "{missing}");
        assert!(missing.ends_with("; cdn.json: HTTP 404"), "{missing}");
        let got = start(&temp, HILLS, &[], &[(SWITCH, doc.clone())]).unwrap();
        let asked = vec![SWITCH.to_owned()];
        assert_eq!(got, (Some("0.0.13".into()), String::new(), asked));
        // Now it is there, also for a session without the network.
        let got = start(&temp, HILLS, &[], &[]).unwrap();
        assert_eq!(got, (Some("0.0.13".into()), String::new(), vec![]));
        let disk = [Mode::Disk, Mode::Disk];
        let got = start(&temp, disk, &[], &[]).unwrap();
        assert_eq!(got.0, Some("0.0.13".into()));
        assert!(got
            .1
            .starts_with("map cells: not used: the switch file does not"));
        assert!(got.2.is_empty());
        // Another switch file, by its address.
        let temp = Temp::new("other");
        let set = [("BNGE_CDN_SWITCH", "x/s.json")];
        let got = start(&temp, HILLS, &set, &[("x/s.json", doc)]).unwrap();
        assert_eq!(got.2, ["x/s.json"]);
    }

    #[test]
    fn the_release_and_the_build_follow_the_settings() {
        let doc = json!({
            "dem": {"bngmt": {"enabled": true, "release": "0.0.13"}},
            "overture": {"release": "2026-12-16.0"},
            "cip": {"enabled": true, "release": "2026-12-16.0"},
        });
        let run = |env: &[(&str, &str)]| {
            let temp = Temp::new("settings");
            start(&temp, BOTH, env, &[(SWITCH, doc.clone())]).unwrap()
        };
        let latest = |base: &str, release: &str| format!("{base}/cip1/{release}/latest.json");
        let (_, notes, asked) = run(&[]);
        assert_eq!(asked[1], latest(TILES, "2026-12-16.0"));
        assert_eq!(
            notes,
            "latest.json: HTTP 404|map cells: not used: no build is known (this \
             server reads Overture 2026-12-16.0, elevation 0.0.13)"
        );
        let base = ("BNGE_CDN_BASE", "https://a.example/");
        assert_eq!(
            run(&[base]).2[1],
            latest("https://a.example", "2026-12-16.0")
        );
        let own = ("BNE_V2_CIP_URL", "https://b.example");
        assert_eq!(
            run(&[base, own]).2[1],
            latest("https://b.example", "2026-12-16.0")
        );
        // Another release by hand: the switch file has no cells for it.
        let older = ("BNGE_OVERTURE_RELEASE", "2026-10-21.0");
        assert_eq!(run(&[older]).2.len(), 1);
        let on = ("BNE_V2_CIP", "on");
        assert_eq!(run(&[older, on]).2[1], latest(TILES, "2026-10-21.0"));
        assert_eq!(run(&[("BNE_V2_CIP", "off")]).2.len(), 1);
        let build = ("BNE_V2_CIP_BUILD", "a1");
        let index = format!("{TILES}/cip1/2026-12-16.0/a1/cells.index.json");
        assert_eq!(run(&[build]).2[1..], [index]);
        // Elevation from elsewhere: no reason to end the start.
        let temp = Temp::new("elsewhere");
        let got = start(&temp, [Mode::Download, Mode::Off], &[], &[]).unwrap();
        assert_eq!(got.0, None);
        assert_eq!(
            got.1,
            "cdn.json: HTTP 404|map cells: not used: no elevation release is known"
        );
    }

    #[test]
    fn the_road_tags_follow_the_settings() {
        let doc = json!({
            "dem": {"bngmt": {"enabled": true, "release": "0.0.13"}},
            "overture": {"release": RELEASE}, "cip": {"enabled": true, "release": RELEASE},
        });
        let cells = format!("{TILES}/cip1/{RELEASE}/{BUILD}/cells.index.json");
        // The addresses asked for road tags, and what the log says of them.
        let run = |more: &[(&str, &str)]| {
            let temp = Temp::new("tags");
            let mut env = vec![("BNGEARTH_JOB_WORKER", "[]"), ("BNE_V2_CIP_BUILD", BUILD)];
            env.extend_from_slice(more);
            let files = [(SWITCH, doc.clone()), (&*cells, index())];
            let (_, notes, mut asked) = start(&temp, BOTH, &env, &files).unwrap();
            assert!(
                notes.contains(&format!("build {BUILD}, 1 parts")),
                "{notes}"
            );
            asked.retain(|url| url.ends_with("/manifest.json"));
            let said = notes
                .split('|')
                .any(|n| n == "map cells: no road tags: HTTP 404");
            assert_eq!(said, !asked.is_empty(), "{notes}");
            asked.join("|")
        };
        let pages = ("BNE_DATA_PAGES", "https://p.example/data");
        let base = ("BNE_OSMTAGS_BASE", "https://t.example/tags");
        assert_eq!(run(&[]), format!("{PAGES}/osmtags/manifest.json"));
        assert_eq!(
            run(&[pages]),
            "https://p.example/data/osmtags/manifest.json"
        );
        assert_eq!(run(&[pages, base]), "https://t.example/tags/manifest.json");
        for off in ["BNE_OSMTAGS_SHARDS", "BNE_RAILTAGS"] {
            assert_eq!(run(&[pages, base, (off, "off")]), "", "{off}");
        }
    }
}
