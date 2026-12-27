//! The one place where a tile that is not on disk can start a download. The
//! download only fills the disk. The reader stays the only judge.
use super::local::{Body, Files};
use super::{Key, Roots};

/// Read a tile. If the disk has no answer and the session has a supply, let it
/// bring what is missing and read once more, never again and again.
pub(super) fn read(
    root: &(impl Roots + ?Sized),
    (zoom, x, y): Key,
    now: f64,
    cancel: &dyn Fn() -> bool,
) -> Option<Body> {
    let files = Files::new(root, zoom, x, y);
    let body = files.read_with(now, root.supply());
    // A tile without its fill rounds only answers if it has no coast.
    let lacks = matches!(body, None | Some(Body::Original(_, None)));
    let Some(supply) = root.supply().filter(|_| lacks) else {
        return body;
    };
    match files.needs(x, y, now) {
        Some(Ok((keys, list))) if supply.prepare(&keys, list, cancel).is_ok() => {
            return files.read_with(now, Some(supply));
        }
        Some(Err(hidden)) => supply.blocked(hidden),
        _ => {}
    }
    body
}

#[cfg(test)]
mod tests {
    use super::super::{points, terrain, Error, Refused, Supply, TileSource, Window};
    use super::*;
    use earth_world::terrain::anchor::Anchor;
    use std::{
        fs,
        path::{Path, PathBuf},
        sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst},
        sync::{Arc, Mutex},
        thread::{scope, yield_now},
    };

    fn image(first: u8) -> Vec<u8> {
        let mut rgb = [128, 100, 0].repeat(512 * 512);
        rgb[1] = first;
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, 512, 512);
        encoder.set_color(png::ColorType::Rgb);
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&rgb).unwrap();
        writer.finish().unwrap();
        bytes
    }

    /// Brings land and notes for what. It refuses if `gate` is 1, waits if 2.
    #[derive(Default)]
    struct Host {
        dir: PathBuf,
        list: AtomicBool,
        gate: AtomicUsize,
        asked: Mutex<Vec<String>>,
    }

    fn put(host: &Host, name: &str, data: &[u8]) {
        let path = host.dir.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, data).unwrap();
    }

    impl Supply for Host {
        fn unlisted(&self, key: Key) -> bool {
            key.0 > 12 && self.list.load(SeqCst) && key.2 >> (key.0 - 6) != 9
        }
        fn prepare(&self, keys: &[Key], list: bool, end: &dyn Fn() -> bool) -> Result<(), Refused> {
            let names = keys.iter().map(|(z, x, y)| format!("{z}/{x}/{y}"));
            let names: Vec<_> = names.collect();
            let asked = format!("{} {list}", names.join(" "));
            self.asked.lock().unwrap().push(asked);
            while self.gate.load(SeqCst) == 2 && !end() {
                yield_now();
            }
            if self.gate.load(SeqCst) != 0 {
                return Err(Refused::Failed);
            }
            self.list.fetch_or(list, SeqCst);
            for name in names.iter().map(|name| format!("{name}.webp")) {
                if !self.dir.join(&name).exists() {
                    put(self, &name, &image(100));
                }
            }
            Ok(())
        }
        fn blocked(&self, (z, x, y): Key) {
            self.asked.lock().unwrap().push(format!("{z}/{x}/{y}.f32z"));
        }
    }

    /// The host, the zooms with originals and the class of every tile.
    struct Root(Arc<Host>, Arc<dyn Supply>, &'static [u32], Option<bool>);

    impl Roots for Root {
        fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
            &self.0.dir
        }
        fn raw_directory(&self, zoom: u32, _: i64, _: i64) -> Option<&Path> {
            self.2.contains(&zoom).then_some(&*self.0.dir)
        }
        fn lidar12(&self, _: i64, _: i64) -> Option<bool> {
            self.3
        }
        fn survey_rounds(&self, _: i64, _: i64) -> Option<u8> {
            self.3.map(|_| 0)
        }
        fn probe_radius(&self, _: i64) -> Option<u8> {
            Some(5)
        }
        fn supply(&self) -> Option<&Arc<dyn Supply>> {
            Some(&self.1)
        }
    }

    impl Drop for Root {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0.dir);
        }
    }

    const ALL: &[u32] = &[10, 12, 13, 14, 15, 16];
    const LAND: Option<[f32; 2]> = Some([100.; 2]);

    fn root(zooms: &'static [u32], class: Option<bool>) -> Root {
        static COUNTER: AtomicUsize = AtomicUsize::new(0);
        let name = format!("{}-{}", std::process::id(), COUNTER.fetch_add(1, SeqCst));
        let host = Arc::new(Host {
            dir: std::env::temp_dir().join(format!("earth-download-{name}")),
            ..Host::default()
        });
        Root(host.clone(), host, zooms, class)
    }

    fn cache(root: &Root) -> terrain::Cache<'_> {
        terrain::Cache {
            root,
            now: 0.,
            budget_mib: 9,
        }
    }

    impl Root {
        /// The first two heights, and what the host was asked for.
        fn read(&self, key: Key) -> (Option<[f32; 2]>, String) {
            let tile = read(self, key, 0., &|| false).and_then(|body| body.decode());
            let asked = std::mem::take(&mut *self.0.asked.lock().unwrap());
            (tile.map(|t| [t[0], t[1]]), asked.join(", "))
        }
    }

    #[test]
    fn a_tile_brings_its_ancestor_and_what_the_ground_filter_needs() {
        let near = "12/9/9 12/8/8 12/9/8 12/10/8 12/8/9 12/10/9 12/8/10 12/9/10 12/10/10";
        let edge = "12/4095/0 12/4094/0 12/0/0 12/4094/1 12/4095/1 12/0/1 true";
        for (key, zooms, class, asked) in [
            ((12, 9, 9), ALL, Some(true), "12/9/9 false"),
            ((12, 9, 9), ALL, Some(false), &format!("{near} false")),
            ((12, 9, 9), ALL, None, &format!("{near} true")),
            ((13, 18, 19), ALL, Some(true), "12/9/9 true"),
            ((16, 65535, 3), ALL, None, edge),
            ((10, 7, 8), ALL, Some(true), "10/7/8 false"),
            // Canada has no originals below zoom 15, Hong Kong none from there on.
            ((16, 5, 5), &[10, 15, 16], None, ""),
            ((10, 5, 5), &[12], None, ""),
            ((16, 5, 5), &[10, 12, 13, 14], None, ""),
            ((16, 5, 5), &[10, 12, 16], None, ""),
        ] {
            let root = root(zooms, class);
            let tile = LAND.filter(|_| !asked.is_empty());
            assert_eq!(root.read(key), (tile, asked.into()), "{key:?}");
            assert_eq!(root.read(key), (tile, String::new()), "{key:?}");
        }
    }

    #[test]
    fn a_coarse_tile_brings_itself_and_the_list_without_a_class() {
        for (key, class, asked) in [
            ((11, 7, 8), Some(false), "11/7/8 false"),
            ((9, 7, 8), Some(true), "9/7/8 false"),
            ((0, 0, 0), None, "0/0/0 true"),
        ] {
            let root = root(&[0, 9, 11], class);
            assert_eq!(root.read(key), (LAND, asked.into()));
            assert_eq!(root.read(key), (LAND, String::new()));
        }
        // On disk with a hole: only without a class the list decides.
        for (class, asked) in [(Some(false), ""), (None, "11/7/8 true")] {
            let root = root(&[11], class);
            put(&root.0, "11/7/8.webp", &image(0));
            assert_eq!(root.read((11, 7, 8)), (Some([0., 100.]), asked.into()));
        }
        // A question that needs four tiles ends with the first that fails.
        let root = root(&[11], Some(true));
        let ask = || points(&root, 11, &[0.], &[0.], 4, 0., || false).is_ok();
        root.0.gate.store(1, SeqCst);
        assert!(!ask());
        assert_eq!(root.0.asked.lock().unwrap().len(), 1);
        root.0.gate.store(0, SeqCst);
        assert!(ask());
    }

    #[test]
    fn a_survey_tile_on_disk_still_needs_the_list_at_a_coast() {
        let root = root(ALL, None);
        put(&root.0, "10/7/8.webp", &image(0));
        put(&root.0, "10/7/9.webp", &image(100));
        for (gate, coast) in [(1, None), (0, Some([0., 100.]))] {
            root.0.gate.store(gate, SeqCst);
            assert_eq!(root.read((10, 7, 8)), (coast, "10/7/8 true".into()));
            assert_eq!(root.read((10, 7, 9)).0, LAND);
        }
    }

    #[test]
    fn a_damaged_file_is_neither_a_tile_nor_absent() {
        let root = root(ALL, Some(true));
        put(&root.0, "13/6/8.webp", b"short");
        for (key, tile) in [((13, 7, 8), LAND), ((13, 6, 8), None)] {
            assert_eq!(root.read(key), (tile, "12/3/4 true".into()));
        }
        put(&root.0, "15/32767/4608.webp", &image(100));
        assert_eq!(root.read((16, 65535, 9216)).0, None, "a coarser stand-in");
        // A processed one hides an original that a download could bring.
        for (key, name) in [
            ((10, 5, 5), "10/5/5.f32z"),
            ((16, 80, 100), "15/40/50.f32z"),
            ((16, 80, 112), "12/5/7.f32z"),
        ] {
            put(&root.0, name, b"damaged");
            assert_eq!(root.read(key), (None, name.into()));
        }
        // A good one above only lacks the proof that nothing finer exists.
        let good = earth_float_cache::pack(&[7.; 512 * 512], 1).unwrap();
        put(&root.0, "12/5/7.f32z", &good);
        root.0.list.store(false, SeqCst);
        assert_eq!(root.read((16, 80, 112)).1, " true");
    }

    #[test]
    fn a_window_and_a_kept_block_start_no_download() {
        let root = root(ALL, Some(true));
        let window = || Window::pinned(&root, 14, [(8191, 8191)], 4, 0.).unwrap();
        assert!(window().cells[&(8191, 8191)].heights().is_none());
        assert!(root.0.asked.lock().unwrap().is_empty());
        // A ground question brings its tiles before it samples them.
        let ask = |stop: bool| points(&root, 14, &[0.], &[0.], 4, 0., || stop);
        assert_eq!(ask(true), Err(Error::Cancelled));
        assert_eq!(ask(false), Ok(vec![100.]));
        assert!(window().cells[&(8191, 8191)].heights().is_some());
        let anchor = Arc::new(Anchor::new(0., 0., 32, 14, 256.));
        let mut kept = terrain::Reuse::default();
        let cache = cache(&root);
        for reused in [0, 64] {
            let block = cache.sliding_block(&anchor, (0., 0.), 1., 256, || false, &mut kept);
            block.unwrap();
            assert_eq!(kept.window.reused(), reused);
        }
    }

    #[test]
    fn two_jobs_of_an_anchor_end_with_their_player_or_the_server() {
        let root = &root(ALL, Some(true));
        let cache = &cache(root);
        let anchor = &Anchor::new(0., 0., 32, 14, 256.);
        let job = |left: &AtomicBool| {
            let block = cache.raw_block(anchor, (0., 0.), 1., 256, || left.load(SeqCst));
            block.err()
        };
        let (left, stays) = (&AtomicBool::new(false), &AtomicBool::new(false));
        root.0.gate.store(2, SeqCst);
        scope(|scope| {
            let first = scope.spawn(|| job(left));
            while root.0.asked.lock().unwrap().is_empty() {}
            let second = scope.spawn(|| job(stays));
            left.store(true, SeqCst);
            assert_eq!(first.join().unwrap(), Some(Error::Cancelled));
            // The second waited for the survey of the first and takes its turn.
            while root.0.asked.lock().unwrap().len() < 2 {}
            root.0.gate.store(1, SeqCst);
            let result = second.join().unwrap();
            assert!(matches!(result, Some(Error::Missing { zoom: 10, .. })));
        });
        root.0.gate.store(0, SeqCst);
        assert_eq!(job(stays), None);
    }
}
