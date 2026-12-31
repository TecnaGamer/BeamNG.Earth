//! The files that say which map cells there are: the switch file, the release's
//! latest.json, the build's index, those of the second archives and the manifest
//! of the road tags. They are read once, when the server starts, from the cache or
//! from their hosts, and kept in the cache where the Python server looks for them.
use super::{
    index::{self, Index, Refused, Second, Tags, Wanted, SECOND},
    switch::{self, Choice, Env},
};
use crate::elevation::fetch::{
    client::{Client, Clock, Rules, System},
    store, Transport,
};
use serde_json::Value;
use std::{
    path::{Path, PathBuf},
    sync::{atomic::AtomicBool, mpsc, Arc},
    thread,
    time::{Duration, Instant, UNIX_EPOCH},
};

/// The switch file and latest.json are not asked for again for so long
/// (overturepick.SWITCH_TTL_S).
const FRESH: f64 = 3600.;
/// The start waits so long for each of them (overturepick.PICK_S). A later
/// answer is kept for the next start.
const SHORT: Duration = Duration::from_secs(5);
/// And for the index, 3 MB: nothing is built without it.
const LONG: Duration = Duration::from_secs(60);
/// And for the indexes of all second archives together, 0.7 MB.
const OTHERS: Duration = Duration::from_secs(20);
const LATEST_LIMIT: usize = 4096;
/// The manifest of the road tags, a new one each week (pagesdata.MANIFEST_TTL_S).
const FRESH_TAGS: f64 = 24. * 3600.;

/// One request, and none again for ten seconds (netfetch's policy).
const SWITCH: Rules = Rules {
    rate: 0.1,
    burst: 1.,
    spare: 0.,
    attempts: 1,
    delay: 0.,
    ..Rules::TILES
};
/// The tile host, but given up earlier (netfetch's lane "cip"), and asked again
/// every 30 s: a player waits for the map, and one request does no harm.
pub(super) const CELLS: Rules = Rules {
    attempts: 2,
    delay: 0.25,
    open: 30.,
    ..Rules::TILES
};

/// A host, and the first part of an address there.
struct Host {
    base: String,
    client: Arc<Client>,
}

pub struct Source {
    /// The cache folder of the server, with `cdn` and `mapdata` in it.
    cache: PathBuf,
    clock: Arc<dyn Clock>,
    /// None: no request, whatever is missing.
    switch: Option<Host>,
    tiles: Option<Host>,
    /// For the log.
    notes: Vec<String>,
}

/// A build that this server can read.
pub struct Build {
    pub overture: String,
    pub name: String,
    pub index: Index,
}

/// So long ago, for the log.
fn ago(seconds: f64) -> String {
    match seconds.max(0.) / 60. {
        minutes if minutes < 120. => format!("{minutes:.0} min"),
        minutes if minutes < 2880. => format!("{:.0} h", minutes / 60.),
        minutes => format!("{:.0} days", minutes / 1440.),
    }
}

/// Is a downloaded file kept in the cache?
#[derive(Clone, Copy, PartialEq)]
enum Keep {
    /// If that is possible. Without a copy, the next start asks again.
    Maybe,
    /// The Python worker reads it there: elsewhere it is of no use.
    Must,
    /// Not here, but by the one who asks, who may have given up.
    Not,
}

type Check<T> = Box<dyn Fn(&[u8]) -> Result<T, String> + Send>;

type Answer<T> = mpsc::Receiver<Result<T, String>>;

/// One of the files.
struct Wants<T> {
    name: &'static str,
    path: PathBuf,
    limit: usize,
    patience: Duration,
    check: Check<T>,
}

impl<T: Send + 'static> Wants<T> {
    /// The copy in the cache, and its age in seconds. A damaged one is none.
    fn copy(&self, wall: f64) -> Option<(T, f64)> {
        let got = (self.check)(&store::read(&self.path, self.limit).ok()?).ok()?;
        let changed = self.path.metadata().and_then(|m| m.modified()).ok()?;
        let changed = changed.duration_since(UNIX_EPOCH).unwrap_or_default();
        Some((got, wall - changed.as_secs_f64()))
    }

    /// The file from its host. What is not whole or not right is not kept.
    fn ask(self, client: &Arc<Client>, url: String) -> Result<T, String> {
        self.wait(client, url, Keep::Maybe)
    }

    /// The same for a file that the Python worker reads from the cache: it is
    /// of no use if it cannot be kept there.
    fn need(self, client: &Arc<Client>, url: String) -> Result<T, String> {
        self.wait(client, url, Keep::Must)
    }

    fn wait(self, client: &Arc<Client>, url: String, keep: Keep) -> Result<T, String> {
        let patience = self.patience;
        let told = self.begin(client, url, keep)?;
        told.recv_timeout(patience)
            .unwrap_or_else(|_| Err("no answer in time".into()))
    }

    /// The same, but the answer comes later.
    fn begin(self, client: &Arc<Client>, url: String, keep: Keep) -> Result<Answer<T>, String> {
        let client = Arc::clone(client);
        let (tell, told) = mpsc::channel();
        let ask = move || {
            let got = client.get(&url, self.limit, &AtomicBool::new(false));
            let got = got.and_then(|body| {
                let got = (self.check)(&body)?;
                if keep == Keep::Not {
                    return Ok(got);
                }
                match store::put(&self.path, &body, |_| false) {
                    // Another program may have put it there meanwhile.
                    Err(e) if keep == Keep::Must && self.copy(0.).is_none() => {
                        Err(format!("it cannot be kept in the cache: {e}"))
                    }
                    _ => Ok(got),
                }
            });
            let _ = tell.send(got);
        };
        let named = thread::Builder::new().name("cells-start".into());
        named.spawn(ask).map_err(|_| "no thread")?;
        Ok(told)
    }
}

impl Source {
    /// `switch` is the address of the switch file, `tiles` that of the tile
    /// host, each with the way to it. None: only what is in the cache.
    pub fn new(
        cache: &Path,
        switch: Option<(String, Arc<dyn Transport>)>,
        tiles: Option<(String, Arc<dyn Transport>)>,
    ) -> Self {
        Self::with_clock(cache, switch, tiles, Arc::new(System(Instant::now())))
    }

    fn with_clock(
        cache: &Path,
        switch: Option<(String, Arc<dyn Transport>)>,
        tiles: Option<(String, Arc<dyn Transport>)>,
        clock: Arc<dyn Clock>,
    ) -> Self {
        let host = |(base, transport): (String, _), rules| Host {
            base: base.trim_end_matches('/').to_owned(),
            client: Arc::new(Client::with_rules(transport, Arc::clone(&clock), rules)),
        };
        Self {
            cache: cache.to_owned(),
            switch: switch.map(|s| host(s, SWITCH)),
            tiles: tiles.map(|t| host(t, CELLS)),
            clock,
            notes: Vec::new(),
        }
    }

    /// What is worth a line in the log since the last call.
    pub fn notes(&mut self) -> Vec<String> {
        std::mem::take(&mut self.notes)
    }

    /// The copy if it is fresh, else the host's file, else the copy again.
    fn current<T: Send + 'static>(
        &mut self,
        wants: Wants<T>,
        host: impl Fn(&Self) -> Option<(Arc<Client>, String)>,
    ) -> Option<T> {
        let (name, copy) = (wants.name, wants.copy(self.clock.wall()));
        // A time in the future is no reason to ask at every start.
        if copy.as_ref().is_some_and(|(_, age)| *age < FRESH) {
            return copy.map(|c| c.0);
        }
        let Some((client, url)) = host(self) else {
            return copy.map(|c| c.0);
        };
        match (wants.ask(&client, url), copy) {
            (Ok(got), _) => Some(got),
            (Err(cause), Some((old, age))) => {
                let age = ago(age);
                let note = format!("{name}: {cause}: the copy from {age} ago is used");
                self.notes.push(note);
                Some(old)
            }
            (Err(cause), None) => {
                self.notes.push(format!("{name}: {cause}"));
                None
            }
        }
    }

    /// The switch file (cdn.switch), an empty object if nobody knows it.
    pub fn switch(&mut self) -> Value {
        let wants = Wants {
            name: "cdn.json",
            path: self.cache.join("cdn").join("cdn.json"),
            limit: switch::LIMIT,
            patience: SHORT,
            check: Box::new(|data| switch::parse(data).ok_or("no switch file".into())),
        };
        let host = |s: &Self| {
            let host = s.switch.as_ref()?;
            Some((Arc::clone(&host.client), host.base.clone()))
        };
        self.current(wants, host)
            .unwrap_or_else(|| serde_json::json!({}))
    }

    /// The build that the project recommends for a release.
    fn latest(&mut self, overture: &str) -> Option<String> {
        let wants = Wants {
            name: "latest.json",
            // The Python server keeps no copy: the release is in the name.
            path: self
                .cache
                .join("cdn")
                .join(format!("cip_latest_{overture}.json")),
            limit: LATEST_LIMIT,
            patience: SHORT,
            check: Box::new(|data| switch::latest(data).ok_or("it names no build".into())),
        };
        self.current(wants, |s| {
            let host = s.tiles.as_ref()?;
            let url = format!("{}/cip1/{overture}/latest.json", host.base);
            Some((Arc::clone(&host.client), url))
        })
    }

    /// The build of the session, or why it has none. `elevation` is the release
    /// of the elevation packs, `namespace` the id of what is made from them.
    pub fn build(
        &mut self,
        env: Env<'_>,
        switch: &Value,
        overture: &str,
        elevation: &str,
        namespace: &str,
    ) -> Result<Build, String> {
        let name = match switch::choose(env, switch, overture) {
            Choice::Off(why) => return Err(why.into()),
            Choice::Build(name) => name,
            Choice::Latest => self.latest(overture).ok_or("no build is known")?,
        };
        let folder = self
            .cache
            .join("mapdata/raw/cip")
            .join(overture)
            .join(&name);
        let path = folder.join("cells").join("index.json");
        let own = [overture, &name, elevation, namespace].map(str::to_owned);
        let read = move |data: &[u8]| {
            let [overture, build, elevation, namespace] = &own;
            let want = Wanted {
                overture,
                build,
                elevation,
                namespace,
            };
            Index::read(data, &want)
        };
        // A build never changes: its index is never too old, only damaged.
        let copy = store::read(&path, index::LIMIT)
            .ok()
            .map(|data| read(&data));
        let index = match copy {
            Some(Ok(index)) => index,
            // The host would say the same.
            Some(Err(why @ (Refused::Overture(_) | Refused::Elevation(_)))) => {
                return Err(why.to_string())
            }
            other => {
                let why = other.and_then(Result::err).map(|why| why.to_string());
                let Some(host) = &self.tiles else {
                    return Err(why.unwrap_or("its index is not in the cache".into()));
                };
                let wants = Wants {
                    name: "index",
                    path,
                    limit: index::LIMIT,
                    patience: LONG,
                    check: Box::new(move |data| read(data).map_err(|why| why.to_string())),
                };
                let url = format!("{}/cip1/{overture}/{name}/cells.index.json", host.base);
                wants.need(&host.client, url)?
            }
        };
        Ok(Build {
            overture: overture.to_owned(),
            name,
            index,
        })
    }

    /// The indexes of the second archives (bnwt.py): all four or none, and why.
    /// Their content never changes under one address.
    pub fn second(
        &mut self,
        way: Option<&(String, Arc<dyn Transport>)>,
        overture: &str,
    ) -> Result<Vec<(&'static str, Index)>, String> {
        let folder = self.cache.join("mapdata/raw/bnwt").join(overture);
        let client = way.map(|(base, transport)| {
            let (transport, clock) = (Arc::clone(transport), Arc::clone(&self.clock));
            let client = Arc::new(Client::with_rules(transport, clock, CELLS));
            (base.trim_end_matches('/'), client)
        });
        let ask = |archive: Second| {
            let release = overture.to_owned();
            let check = move |data: &[u8]| {
                Index::second(data, &archive, &release).map_err(|why| why.to_string())
            };
            let wants = Wants {
                name: archive.name,
                path: folder.join(archive.name).join("index.json"),
                limit: index::LIMIT,
                patience: OTHERS,
                check: Box::new(check),
            };
            if let Some((index, _)) = wants.copy(0.) {
                return Ok((archive.name, Ok(index)));
            }
            let (base, client) = client.as_ref().ok_or("not in the cache")?;
            // bnwt.index_url: the versions of the format and of the content.
            let url = format!("{base}/bnwt2/{overture}/{}.c1.index.json", archive.name);
            Ok((archive.name, Err(wants.begin(client, url, Keep::Must)?)))
        };
        // Asked for at the same time.
        let asked: Vec<Result<_, String>> = SECOND.into_iter().map(ask).collect();
        let end = Instant::now() + OTHERS;
        let index = |asked| {
            let (name, index): (_, Result<Index, Answer<Index>>) = asked?;
            let index = index.or_else(|answer| {
                let left = end.saturating_duration_since(Instant::now());
                let late = |_| Err("no answer in time".into());
                answer.recv_timeout(left).unwrap_or_else(late)
            });
            let index = index.map_err(|why| format!("{name}: {why}"))?;
            Ok((name, index))
        };
        asked.into_iter().map(index).collect()
    }

    /// The build of the road tags, by the manifest in the folder `base` at its
    /// host. The worker reads the copy in the cache, too, and takes it whatever
    /// its age: from here on, nothing in this session may replace it.
    pub fn tags(&mut self, (base, way): &(String, Arc<dyn Transport>)) -> Result<Tags, String> {
        let base = base.trim_end_matches('/');
        let path = self.cache.join("pagesdata/osmtags/manifest.json");
        let folder = base.to_owned();
        let wants = Wants {
            name: "road tags",
            path: path.clone(),
            limit: index::TAGS_LIMIT,
            patience: SHORT,
            check: Box::new(move |data| {
                let tags = Tags::read(data, &folder).map_err(|why| why.to_string())?;
                Ok((tags, data.to_vec()))
            }),
        };
        let copy = wants.copy(self.clock.wall());
        let copy = copy.map(|((tags, _), age)| (tags, age));
        let copy = match copy {
            Some((tags, age)) if age < FRESH_TAGS => return Ok(tags),
            copy => copy,
        };
        let clock = Arc::clone(&self.clock);
        let client = Arc::new(Client::with_rules(Arc::clone(way), clock, SWITCH));
        let got = wants.wait(&client, format!("{base}/manifest.json"), Keep::Not);
        let got = got.and_then(|(tags, body)| {
            let kept = store::put(&path, &body, |_| false);
            kept.map_err(|e| format!("it cannot be kept in the cache: {e}"))?;
            Ok(tags)
        });
        match (got, copy) {
            (Err(cause), Some((old, age))) => {
                let age = ago(age);
                let note = format!("road tags: {cause}: the copy from {age} ago is used");
                self.notes.push(note);
                Ok(old)
            }
            (got, _) => got,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::elevation::fetch::{
        client::tests::{answer, Manual},
        store::tests::Temp,
        Answer, Lost,
    };
    use serde_json::json;
    use std::{collections::HashMap, fs, sync::Mutex};

    const RELEASE: &str = "2026-12-16.0";
    const BUILD: &str = "201352aeb0de6437";
    const NAMESPACE: &str = "f858b3afb604ec39";
    /// The time of the tests' clock.
    const NOW: f64 = 784111700.;

    /// Answers by address, each with what was asked.
    #[derive(Default)]
    struct Web {
        files: Mutex<HashMap<String, Vec<u8>>>,
        asked: Mutex<Vec<String>>,
        /// Holds every answer back.
        slow: Mutex<()>,
    }

    impl Transport for Web {
        fn get(&self, url: &str, limit: usize) -> Result<Answer, Lost> {
            self.asked.lock().unwrap().push(url.to_owned());
            drop(self.slow.lock());
            let body = match self.files.lock().unwrap().get(url) {
                None => return answer("404"),
                Some(body) if body == b"io" => return answer("io"),
                Some(body) => body.clone(),
            };
            if body.len() > limit {
                return Err(Lost::TooLarge);
            }
            Ok(Answer {
                body,
                ..answer("ok").ok().unwrap()
            })
        }
    }

    impl Web {
        fn has(&self, url: &str, body: impl AsRef<[u8]>) {
            let body = body.as_ref().to_vec();
            self.files.lock().unwrap().insert(url.into(), body);
        }
        fn asked(&self) -> Vec<String> {
            std::mem::take(&mut self.asked.lock().unwrap())
        }
    }

    fn source(temp: &Temp, web: &Arc<Web>) -> Source {
        let clock = Arc::new(Manual(Mutex::new(0.)));
        let switch = Some(("s/cdn.json".to_owned(), web.clone() as _));
        Source::with_clock(
            &temp.0,
            switch,
            Some(("t/".into(), web.clone() as _)),
            clock,
        )
    }
    fn offline(temp: &Temp) -> Source {
        Source::with_clock(&temp.0, None, None, Arc::new(Manual(Mutex::new(0.))))
    }

    /// A file in the cache, so many seconds old.
    fn old(temp: &Temp, name: &str, body: &str, age: f64) -> PathBuf {
        let path = temp.0.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, body).unwrap();
        let time = UNIX_EPOCH + Duration::from_secs_f64(NOW - age);
        let file = fs::File::options().write(true).open(&path).unwrap();
        file.set_modified(time).unwrap();
        path
    }

    fn index() -> String {
        let inputs: Value = serde_json::from_str(include_str!("tests/inputs.json")).unwrap();
        json!({
            "format": "cip", "version": 1, "archive": "cells", "release": RELEASE,
            "build": BUILD, "inputs": inputs, "coverage": [[0, 0, 16383, 16383]],
            "parts": [{"bytes": 39755, "file": "a.pmtiles", "first": 94965741, "last": 94966224}],
        })
        .to_string()
    }
    fn build(s: &mut Source, switch: &Value, elevation: &str) -> Result<String, String> {
        let got = s.build(Env::default(), switch, RELEASE, elevation, NAMESPACE)?;
        assert_eq!((&*got.overture, got.index.parts().len()), (RELEASE, 1));
        Ok(got.name)
    }

    #[test]
    fn the_switch_file_is_asked_for_once_an_hour() {
        let (temp, web) = (Temp::new("switch"), Arc::new(Web::default()));
        web.has("s/cdn.json", r#"{"a": 2}"#);
        for (age, value, asked) in [(3599., 1, 0), (-9000., 1, 0), (3600., 2, 1)] {
            old(&temp, "cdn/cdn.json", r#"{"a": 1}"#, age);
            let mut s = source(&temp, &web);
            assert_eq!(s.switch(), json!({"a": value}), "{age}");
            assert_eq!((web.asked().len(), s.notes().len()), (asked, 0), "{age}");
        }
        // Kept as it came, and nothing else is left in the folder.
        assert_eq!(
            fs::read(temp.0.join("cdn/cdn.json")).unwrap(),
            br#"{"a": 2}"#
        );
        assert_eq!(temp.files(), ["cdn/cdn.json"]);
        // Without a copy, and with a damaged one.
        for body in [None, Some("{\"a\"")] {
            fs::remove_file(temp.0.join("cdn/cdn.json")).unwrap();
            if let Some(body) = body {
                old(&temp, "cdn/cdn.json", body, 0.);
            }
            assert_eq!(source(&temp, &web).switch(), json!({"a": 2}));
            assert_eq!(web.asked(), ["s/cdn.json"]);
        }
    }

    #[test]
    fn a_bad_answer_leaves_the_old_switch_file() {
        let large = format!("{{\"a\": \"{}\"}}", "x".repeat(switch::LIMIT));
        for (body, cause) in [
            ("io", "reset"),
            ("[1]", "no switch file"),
            ("{\"a\":", "no switch file"),
            ("<html>no</html>", "HTTP 200, a web page"),
            (&large, "more than 262144 bytes"),
        ] {
            let (temp, web) = (Temp::new("bad-switch"), Arc::new(Web::default()));
            web.has("s/cdn.json", body);
            let mut s = source(&temp, &web);
            assert_eq!(s.switch(), json!({}));
            assert_eq!(s.notes(), [format!("cdn.json: {cause}")]);
            assert_eq!((temp.files().len(), web.asked().len()), (0, 1));
            let path = old(&temp, "cdn/cdn.json", r#"{"a": 1}"#, 18000.);
            let mut s = source(&temp, &web);
            assert_eq!(s.switch(), json!({"a": 1}));
            let note = format!("cdn.json: {cause}: the copy from 5 h ago is used");
            assert_eq!(s.notes(), [note]);
            assert_eq!(fs::read(path).unwrap(), br#"{"a": 1}"#);
        }
    }

    #[test]
    fn without_a_network_the_cache_is_enough() {
        let temp = Temp::new("offline");
        let on = json!({"cip": {"enabled": true, "release": RELEASE}});
        let mut s = offline(&temp);
        assert_eq!(s.switch(), json!({}));
        assert_eq!(
            build(&mut s, &on, "0.0.13").unwrap_err(),
            "no build is known"
        );
        old(&temp, "cdn/cdn.json", &on.to_string(), 1e7);
        assert_eq!(s.switch(), on);
        let latest = format!("cdn/cip_latest_{RELEASE}.json");
        old(&temp, &latest, &json!({"build": BUILD}).to_string(), 1e7);
        let missing = "its index is not in the cache";
        assert_eq!(build(&mut s, &on, "0.0.13").unwrap_err(), missing);
        let path = format!("mapdata/raw/cip/{RELEASE}/{BUILD}/cells/index.json");
        old(&temp, &path, "{", 0.);
        assert!(build(&mut s, &on, "0.0.13")
            .unwrap_err()
            .contains("damaged"));
        old(&temp, &path, &index(), 1e7);
        assert_eq!(build(&mut s, &on, "0.0.13").unwrap(), BUILD);
        assert!(s.notes().is_empty());
    }

    #[test]
    fn a_build_is_found_and_kept() {
        let (temp, web) = (Temp::new("build"), Arc::new(Web::default()));
        let on = json!({"cip": {"enabled": true, "release": RELEASE}});
        let latest = format!("t/cip1/{RELEASE}/latest.json");
        let address = format!("t/cip1/{RELEASE}/{BUILD}/cells.index.json");
        web.has(&latest, json!({"build": BUILD}).to_string());
        web.has(&address, index());
        assert_eq!(
            build(&mut source(&temp, &web), &on, "0.0.13").unwrap(),
            BUILD
        );
        assert_eq!(web.asked(), [&*latest, &address]);
        let path = format!("mapdata/raw/cip/{RELEASE}/{BUILD}/cells/index.json");
        assert_eq!(
            temp.files(),
            [format!("cdn/cip_latest_{RELEASE}.json"), path.clone()]
        );
        assert_eq!(fs::read_to_string(temp.0.join(&path)).unwrap(), index());
        // A build that the switch file names needs no latest.json.
        let named = json!({"cip": {"enabled": true, "release": RELEASE, "build": BUILD}});
        assert_eq!(
            build(&mut source(&temp, &web), &named, "0.0.13").unwrap(),
            BUILD
        );
        assert!(web.asked().is_empty());
        // A damaged copy is replaced.
        old(&temp, &path, &index()[1..], 0.);
        assert_eq!(
            build(&mut source(&temp, &web), &named, "0.0.13").unwrap(),
            BUILD
        );
        assert_eq!(web.asked(), [&*address]);
        assert_eq!(fs::read_to_string(temp.0.join(&path)).unwrap(), index());
        // Another elevation release: asking again would not help.
        let refused = build(&mut source(&temp, &web), &named, "0.0.12").unwrap_err();
        assert_eq!(refused, "made with elevation \"0.0.13\"");
        assert!(web.asked().is_empty());
        let off = json!({"cip": {"enabled": false}});
        assert!(build(&mut source(&temp, &web), &off, "0.0.13").is_err());
        assert!(web.asked().is_empty());
    }

    #[test]
    fn an_index_that_does_not_fit_is_not_kept() {
        let named = json!({"cip": {"enabled": true, "release": RELEASE, "build": BUILD}});
        let address = format!("t/cip1/{RELEASE}/{BUILD}/cells.index.json");
        for (body, elevation, asked) in [
            (index().replace("cells", "tiles"), "0.0.13", 1),
            (
                index().replace("\"lidar_gaps\":true", "\"lidar_gaps\":false"),
                "0.0.13",
                1,
            ),
            (index(), "0.0.12", 1),
            ("io".into(), "0.0.13", 2), // tried again
        ] {
            let (temp, web) = (Temp::new("bad-index"), Arc::new(Web::default()));
            web.has(&address, body);
            assert!(build(&mut source(&temp, &web), &named, elevation).is_err());
            assert_eq!((temp.files().len(), web.asked().len()), (0, asked));
        }
    }

    #[test]
    fn an_index_that_cannot_be_kept_is_none() {
        let (temp, web) = (Temp::new("full"), Arc::new(Web::default()));
        let on = json!({"cip": {"enabled": true, "release": RELEASE}});
        web.has(
            &format!("t/cip1/{RELEASE}/latest.json"),
            json!({"build": BUILD}).to_string(),
        );
        web.has(
            &format!("t/cip1/{RELEASE}/{BUILD}/cells.index.json"),
            index(),
        );
        // Files where the folders should be: nothing can be written there.
        old(&temp, "cdn", "", 0.);
        old(&temp, "mapdata/raw/cip", "", 0.);
        let why = build(&mut source(&temp, &web), &on, "0.0.13").unwrap_err();
        assert!(why.starts_with("it cannot be kept in the cache: "), "{why}");
        // latest.json is only for this server: it was used without a copy.
        assert_eq!(web.asked().len(), 2);
        fs::remove_file(temp.0.join("mapdata/raw/cip")).unwrap();
        let got = build(&mut source(&temp, &web), &on, "0.0.13");
        assert_eq!(got.unwrap(), BUILD);
    }

    #[test]
    fn a_late_answer_is_kept_for_the_next_start() {
        let (temp, web) = (Temp::new("late"), Arc::new(Web::default()));
        web.has("s/cdn.json", r#"{"a": 1}"#);
        let host = source(&temp, &web).switch.unwrap();
        let wants = Wants {
            name: "cdn.json",
            path: temp.0.join("cdn.json"),
            limit: 100,
            patience: Duration::from_millis(20),
            check: Box::new(|data| switch::parse(data).ok_or(String::new())),
        };
        let held = web.slow.lock().unwrap();
        let late = wants.ask(&host.client, host.base.clone());
        assert_eq!(late.unwrap_err(), "no answer in time");
        assert!(temp.files().is_empty());
        drop(held);
        let end = Instant::now() + Duration::from_secs(10);
        while temp.files() != ["cdn.json"] {
            assert!(Instant::now() < end);
            thread::sleep(Duration::from_millis(5));
        }
    }

    #[test]
    fn an_age_is_easy_to_read() {
        for (seconds, text) in [
            (-5., "0 min"),
            (7140., "119 min"),
            (18000., "5 h"),
            (864000., "10 days"),
        ] {
            assert_eq!(ago(seconds), text);
        }
    }
}
