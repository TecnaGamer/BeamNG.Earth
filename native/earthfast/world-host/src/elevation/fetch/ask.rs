//! Elevation for the Python worker's jobs. The worker names the tiles that its
//! cache lacks, and goes on when each of them, or the record of its absence, is
//! on disk. Without them the job is given up: no block is made with stand-ins.
use super::{Packs, Want, PATIENCE};
use crate::{
    elevation::mirror::{Key, Refused, Supply as _},
    jobs::{self, Order, Reply, Supply},
};
use serde_json::Value;
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::{channel, Receiver, TryRecvError},
        Arc,
    },
    thread,
};

/// Mapterhorn's tiles, zoom 0 to 16.
const TILES: &str = "elevation";
/// Its file list. The worker needs it to know which tiles there are. The key
/// has no meaning.
const LIST: &str = "elevation-list";
/// AWS's tiles, which the server reads where Mapterhorn has none: at sea.
const SEA: &str = "elevation-sea";

/// The elevation of a session for its worker, and what else it may ask for.
pub struct ForJobs {
    packs: Arc<Packs>,
    rest: Option<Arc<dyn Supply>>,
}

impl ForJobs {
    pub fn new(packs: Arc<Packs>, rest: Option<Arc<dyn Supply>>) -> Self {
        Self { packs, rest }
    }
}

impl Packs {
    /// All that one question names. Blocks.
    fn answer(
        &self,
        archive: &str,
        keys: &[Key],
        cancel: &dyn Fn() -> bool,
    ) -> Result<(), Refused> {
        let inside = |&(z, x, y): &Key| z <= 16 && [x, y].iter().all(|v| (0..1 << z).contains(v));
        if !keys.iter().all(inside) {
            return Err(Refused::Failed);
        }
        let end = self.0.clock.now() + PATIENCE;
        match archive {
            LIST if self.0.list.get().is_some() => Ok(()),
            LIST => self.bring(&[Want::List], end, cancel),
            SEA => {
                let known = |key: &&Key| self.0.store.sea(**key).is_none();
                let wants: Vec<_> = keys.iter().filter(known).copied().map(Want::Sea).collect();
                self.bring(&wants, end, cancel)?;
                let all = keys.iter().all(|&key| self.0.store.sea(key).is_some());
                all.then_some(()).ok_or(Refused::Failed)
            }
            _ => {
                let (deep, packed): (Vec<_>, Vec<_>) = keys.iter().partition(|key| key.0 > 12);
                if !packed.is_empty() {
                    self.prepare(&packed, false, cancel)?;
                }
                if deep.is_empty() {
                    return Ok(());
                }
                self.deeper(&deep, &|_| true, cancel)
            }
        }
    }
}

/// A question on its way, on a thread of its own: the downloads block.
struct Asked {
    end: Receiver<Result<(), Refused>>,
    left: Arc<AtomicBool>,
}

impl Drop for Asked {
    fn drop(&mut self) {
        self.left.store(true, Ordering::Relaxed);
    }
}

impl Order for Asked {
    fn state(&mut self) -> Reply {
        let why = match self.end.try_recv() {
            Err(TryRecvError::Empty) => return Reply::Waiting,
            Ok(Ok(())) => return Reply::Ready,
            Ok(Err(Refused::Regional)) => "its regional lidar has no readable archive",
            Ok(Err(Refused::Cancelled)) => "the server stops",
            Ok(Err(Refused::Failed)) | Err(TryRecvError::Disconnected) => {
                "its elevation could not be downloaded"
            }
        };
        Reply::Failed(why.into())
    }
}

impl Supply for ForJobs {
    fn order(&self, archive: &str, keys: &[jobs::Key]) -> Box<dyn Order> {
        let Some(&name) = [TILES, LIST, SEA].iter().find(|name| **name == archive) else {
            return jobs::order(self.rest.as_deref(), archive, keys);
        };
        let keys: Vec<Key> = (keys.iter())
            .map(|&(z, x, y)| (z.into(), x.into(), y.into()))
            .collect();
        let ((to, end), left) = (channel(), Arc::<AtomicBool>::default());
        let (packs, gone) = (self.packs.clone(), left.clone());
        // At most jobs::questions::OPEN at a time. One that cannot start drops `to`.
        let _ = thread::Builder::new()
            .name("elevation-ask".into())
            .spawn(move || to.send(packs.answer(name, &keys, &|| gone.load(Ordering::Relaxed))));
        Box::new(Asked { end, left })
    }

    fn hello(&self, cells: &Value) {
        if let Some(rest) = &self.rest {
            rest.hello(cells);
        }
    }

    fn tags(&self, build: &Value) {
        if let Some(rest) = &self.rest {
            rest.tags(build);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{
        super::{
            client::tests::answer,
            tests::{behind, open, set, until, with, Set, WEST},
        },
        *,
    };
    use std::{fs, sync::Mutex};

    const PNG: &[u8] = b"\x89PNG\r\n\x1a\n some pixels IEND\xaeB`\x82";

    fn end(order: &mut Box<dyn Order>) -> Reply {
        for _ in 0..20_000 {
            match order.state() {
                Reply::Waiting => thread::sleep(std::time::Duration::from_millis(1)),
                reply => return reply,
            }
        }
        panic!("the question does not end")
    }

    fn ask(packs: &Arc<Packs>, archive: &str, keys: &[jobs::Key]) -> Reply {
        end(&mut ForJobs::new(packs.clone(), None).order(archive, keys))
    }

    fn lost() -> Reply {
        Reply::Failed("its elevation could not be downloaded".into())
    }

    fn west() -> jobs::Key {
        (WEST.0 as u8, WEST.1 as u32, WEST.2 as u32)
    }

    #[test]
    fn a_question_ends_when_its_tiles_or_their_absence_are_on_disk() {
        let s = set(|_| None);
        // The second is not in the pack, the third one's pack is not in the index.
        let keys = [west(), (10, 576, 392), (10, 3, 3)];
        assert_eq!(ask(&s.packs, TILES, &keys), Reply::Ready);
        assert_eq!(s.asked(), "10/72/49.bngp index.bin");
        let tiles = s.temp.0.join("dem/mapterhorn/0.0.13/10");
        assert!(tiles.join("579/394.webp").is_file());
        for (x, y) in [(576, "392 "), (3, "3 ")] {
            let misses = fs::read_to_string(tiles.join(format!("{x}/_misses"))).unwrap();
            assert!(misses.lines().any(|line| line.starts_with(y)), "{misses}");
        }
        assert_eq!(ask(&s.packs, TILES, &keys), Reply::Ready);
        assert_eq!(s.asked(), "");
        // The list is a question of its own, and asked for once.
        for asked in ["download_urls.json", ""] {
            assert_eq!(ask(&s.packs, LIST, &[(0, 0, 0)]), Reply::Ready);
            assert_eq!(s.asked(), asked);
        }
        assert!(s
            .temp
            .0
            .join("dem/mapterhorn/0.0.13/download_urls.json")
            .is_file());
    }

    #[test]
    fn a_place_at_sea_has_the_tiles_of_aws() {
        let s = set(|path| match path {
            "terrarium/11/4/5.png" => Some(with(PNG.into())),
            "terrarium/11/4/6.png" => Some(answer("410")),
            _ => Some(answer("404r")),
        });
        let keys = [(11, 4, 5), (11, 4, 6), (11, 5, 5)];
        assert_eq!(ask(&s.packs, SEA, &keys), Reply::Ready);
        let all = "terrarium/11/4/5.png terrarium/11/4/6.png terrarium/11/5/5.png";
        assert_eq!(s.asked(), all);
        // Dem._path and missindex.record of the Python server.
        let files = s.temp.files();
        let here: Vec<_> = files.iter().filter(|f| f.contains("aws-")).collect();
        let want = ["4/5.png", "4/_misses", "5/_misses"];
        assert_eq!(
            here,
            want.map(|f| format!("dem/aws-terrarium/11/{f}"))
                .iter()
                .collect::<Vec<_>>()
        );
        let folder = s.temp.0.join("dem/aws-terrarium/11");
        assert_eq!(fs::read(folder.join("4/5.png")).unwrap(), PNG);
        assert_eq!(
            fs::read_to_string(folder.join("4/_misses")).unwrap(),
            "6 784111700\n"
        );
        // Also in a later session without the network.
        let later = open(&s.temp, None, s.clock.clone());
        assert_eq!(ask(&later, SEA, &keys), Reply::Ready);
        assert_eq!(ask(&later, SEA, &[(11, 9, 9)]), lost());
        assert_eq!(ask(&s.packs, SEA, &keys), Reply::Ready);
        assert_eq!(s.asked(), "");
    }

    #[test]
    fn tiles_of_aws_that_hang_leave_downloads_to_the_packs() {
        let door: Arc<AtomicBool> = Arc::default();
        let held = door.clone();
        let s = set(move |path| {
            until(|| !path.ends_with("png") || held.load(Ordering::SeqCst));
            None
        });
        let jobs = ForJobs::new(s.packs.clone(), None);
        let keys: Vec<jobs::Key> = (0..6).map(|y| (11, 4, y)).collect();
        let sea = jobs.order(SEA, &keys);
        until(|| s.packs.0.board().queue.len() == 4);
        // (Out of the queue is not yet at the web: a slow machine needs a moment.)
        let mut asked = String::new();
        until(|| {
            asked += &s.asked();
            asked.matches("terrarium").count() >= 2
        });
        assert_eq!(asked.matches("terrarium").count(), 2);
        assert_eq!(end(&mut jobs.order(TILES, &[west()])), Reply::Ready);
        // Those that nobody waits for any more are not asked for.
        drop(sea);
        until(|| s.packs.0.board().queue.is_empty());
        door.store(true, Ordering::SeqCst);
        until(|| s.packs.0.board().threads == 0);
        assert_eq!(s.asked(), "10/72/49.bngp index.bin");
    }

    #[test]
    fn what_is_no_tile_is_neither_kept_nor_taken_for_sea() {
        for kind in ["cut", "html", "500", "403", "big"] {
            let s = set(move |_| {
                Some(match kind {
                    "cut" => with(PNG[..PNG.len() - 1].into()),
                    kind => answer(kind),
                })
            });
            assert_eq!(ask(&s.packs, SEA, &[(11, 4, 5)]), lost(), "{kind}");
            assert_eq!(s.temp.files().join(" "), "", "{kind}");
            s.packs.stop();
        }
        let s = set(|_| Some(answer("404r")));
        // Not one pack, and a place that is none.
        for (archive, key) in [
            (TILES, west()),
            (TILES, (2, 4, 0)),
            (SEA, (2, 0, 4)),
            (TILES, (17, 0, 0)),
        ] {
            assert_eq!(ask(&s.packs, archive, &[key]), lost(), "{archive} {key:?}");
        }
        assert_eq!(s.asked(), "index.bin");
    }

    /// A second source, which hears the other questions.
    #[derive(Default)]
    struct Rest(Mutex<Vec<String>>);

    impl Supply for Rest {
        fn order(&self, archive: &str, keys: &[jobs::Key]) -> Box<dyn Order> {
            self.0.lock().unwrap().push(format!("{archive} {keys:?}"));
            jobs::order(None, archive, keys)
        }
        fn hello(&self, cells: &Value) {
            self.0.lock().unwrap().push(format!("hello {cells}"));
        }
        fn tags(&self, build: &Value) {
            self.0.lock().unwrap().push(format!("tags {build}"));
        }
    }

    #[test]
    fn the_other_files_come_from_elsewhere() {
        let s = set(|_| panic!("no request"));
        let rest = Arc::new(Rest::default());
        let all = ForJobs::new(s.packs.clone(), Some(rest.clone()));
        let none = Reply::Failed("this server brings no files".into());
        assert_eq!(end(&mut all.order("cells", &[(14, 1, 2)])), none);
        all.hello(&"a".into());
        all.tags(&"b".into());
        let heard = ["cells [(14, 1, 2)]", "hello \"a\"", "tags \"b\""];
        assert_eq!(*rest.0.lock().unwrap(), heard);
        assert_eq!(ask(&s.packs, "cells", &[(14, 1, 2)]), none);
    }

    #[test]
    fn a_question_that_nobody_waits_for_ends_and_its_pack_still_comes() {
        let door = Arc::<AtomicBool>::default();
        let s: Set = behind(&door);
        let jobs = ForJobs::new(s.packs.clone(), None);
        let (mut one, two) = (jobs.order(TILES, &[west()]), jobs.order(TILES, &[west()]));
        until(|| s.asked().contains("bngp"));
        assert_eq!(one.state(), Reply::Waiting);
        // Only the thread of a question holds the packs besides these two.
        let held = || Arc::strong_count(&s.packs);
        assert_eq!(held(), 4);
        drop(two);
        until(|| held() == 3);
        door.store(true, Ordering::SeqCst);
        assert_eq!(end(&mut one), Reply::Ready);
        // And the end of the session is the end of the questions.
        let mut last = jobs.order(TILES, &[(10, 584, 394)]);
        s.packs.stop();
        assert_eq!(end(&mut last), Reply::Failed("the server stops".into()));
    }
}
