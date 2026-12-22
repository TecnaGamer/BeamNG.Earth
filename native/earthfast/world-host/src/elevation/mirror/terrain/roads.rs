//! Provisional physics from immutable cached DEM and Overture tiles.
//! Missing cells are skipped. Nothing from the job enters the reuse window.
use super::{Anchor, Block, Cache, Error, Paint, Slope, Tiles};
use crate::{map_layers::Layer, map_store::Store, road_tiles::map_only_preview};
use earth_world::{
    geodesy::Frame,
    terrain::{
        resident::RoadGrid,
        roads::{home::footprint, policy::Policy, preview::Corridors, urban::Cover},
    },
};

fn grade(
    grid: &mut RoadGrid,
    frame: &Frame,
    store: &Store,
    mut urban: Option<&mut Cover<'_>>,
    cancel: &impl Fn() -> bool,
) -> Result<(), Error> {
    let (xs, ys) = grid.axes();
    let Ok(cells) = footprint(grid.bounds(), frame, xs, ys, cancel) else {
        return if cancel() {
            Err(Error::Cancelled)
        } else {
            Ok(())
        };
    };
    let policy = Policy::default();
    let mut roads = Corridors::new(grid.bounds());
    let mut batch = store.batch();
    for cell in cells {
        if cancel() {
            return Err(Error::Cancelled);
        }
        let [x, y] = cell.xy();
        let key = (14, i64::from(x), i64::from(y));
        let Ok(out) = batch.query(key, Layer::Roads) else {
            continue;
        };
        if cancel() {
            return Err(Error::Cancelled);
        }
        // A cut feature could have lost a bridge or an endpoint. Do not
        // commit that geometry for this block, even as a provisional road.
        if out.partial != 0 || !out.partial_ids.is_empty() || !out.need.is_empty() {
            continue;
        }
        if let Ok(view) = map_only_preview([&out.columns], policy, urban.as_deref_mut()) {
            roads.extend(frame, &view);
        }
    }
    drop(batch);
    if cancel() {
        return Err(Error::Cancelled);
    }
    grid.flatten(&roads.into_roads(), &policy)
        .map_err(|_| Error::InvalidGrid)?;
    Ok(())
}

impl Cache<'_> {
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn road_block(
        &self,
        anchor: &Anchor,
        center: (f64, f64),
        square: f64,
        size: usize,
        cancel: &(impl Fn() -> bool + Sync),
        paint: Option<&Paint>,
        store: &Store,
    ) -> Result<(Block, Option<Vec<u8>>), Error> {
        let q = self.prepare(anchor, center, square, size, cancel)?;
        let frame = anchor.frame();
        let zoom = anchor.zooms().levels[0];
        #[cfg(feature = "worldcover")]
        if let Some(Paint::Cached { root, fold, lanes }) = paint {
            use earth_world::terrain::cover::{finish, material, warp};
            let mut source = crate::cover::Sampler::new(root);
            let mut classes = Vec::with_capacity(size * size);
            let mut grid = Tiles::with_provider(zoom, &self.pass(cancel))?.cover_road_grid(
                frame,
                center,
                square,
                size,
                q,
                *lanes,
                cancel,
                |lat, lon, a, b| {
                    classes.push(material(source.sample(a, b), lat, lon, crate::cover::dry));
                },
            )?;
            // The DEM provider has dropped. Continue with the same cover
            // snapshot for street votes, then release it before folding.
            grade(
                &mut grid,
                frame,
                store,
                Some(&mut |points| {
                    Ok(points
                        .iter()
                        .map(|&[lon, lat]| {
                            let (a, b) = warp(lat, lon);
                            source.sample(a, b) == 50
                        })
                        .collect())
                }),
                cancel,
            )?;
            drop(source);
            let mut slope = Slope::new(size, square);
            let block = grid.finish(cancel, |zs| slope.row(zs))?;
            let mut ids = finish(size, square, &classes, slope);
            drop(classes);
            if cancel() {
                return Err(Error::Cancelled);
            }
            if *fold {
                earth_world::terrain::fold::fold(&mut ids, size, square);
            }
            return Ok((block, Some(ids)));
        }
        let mut grid = Tiles::with_provider(zoom, &self.pass(cancel))?
            .road_grid(frame, center, square, size, q, cancel)?;
        grade(&mut grid, frame, store, None, cancel)?;
        if let Some(Paint::Slopes(fold)) = paint {
            let mut slope = Slope::new(size, square);
            let block = grid.finish(cancel, |zs| slope.row(zs))?;
            Ok((block, Some(slope.finish(*fold))))
        } else {
            Ok((grid.finish(cancel, |_| {})?, None))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        time::{SystemTime, UNIX_EPOCH},
    };

    #[test]
    fn pinned_crossing_grades_unrounded_heights_and_retries_cache_misses() {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
        let root = std::env::temp_dir().join(format!(
            "earth-road-grid-{}-{}",
            std::process::id(),
            now.as_nanos()
        ));
        let raw = root.join("overture-pmtiles/test/transportation/tiles/14");
        fs::create_dir_all(&raw).unwrap();
        let store = Store::open(&root, "test").unwrap();
        let cache = Cache {
            root: &root,
            budget_mib: 4,
            now: now.as_secs_f64(),
        };
        for zoom in [10, 14] {
            let mid = 1 << (zoom - 1);
            for x in [mid - 1, mid] {
                let path = root.join(format!("{zoom}/{x}"));
                fs::create_dir_all(&path).unwrap();
                for y in [mid - 1, mid] {
                    let z = if x == mid { 108. } else { 100. };
                    fs::write(
                        path.join(format!("{y}.f32z")),
                        earth_float_cache::pack(&vec![z; 512 * 512], 1).unwrap(),
                    )
                    .unwrap();
                }
            }
        }
        let anchor = Anchor::new(0., 0., 32, 14, 256.);
        let center = (0., 0.);
        let plain = cache.raw_block(&anchor, center, 1., 256, || false).unwrap();
        let build = |paint: Option<&Paint>| {
            cache
                .road_block(&anchor, center, 1., 256, &|| false, paint, &store)
                .unwrap()
        };
        assert_eq!(plain.samples(), build(None).0.samples());

        // Synthetic transportation MVT from the dev test writer. The
        // four cells at the equator share two roads and a junction.
        for x in 8189..=8194 {
            let dir = raw.join(x.to_string());
            fs::create_dir_all(&dir).unwrap();
            for y in 8189..=8194 {
                let tile: &[u8] = match (x, y) {
                    (8191, 8192) => include_bytes!("../../../../tests/fixtures/road-8191-8192.mvt"),
                    (8192, 8191) => include_bytes!("../../../../tests/fixtures/road-8192-8191.mvt"),
                    (8192, 8192) => include_bytes!("../../../../tests/fixtures/road-8192-8192.mvt"),
                    _ => &[],
                };
                fs::write(dir.join(format!("{y}.mvt")), tile).unwrap();
            }
        }
        let (graded, ids) = build(None);
        assert!(ids.is_none());
        assert_ne!(plain.samples(), graded.samples());
        let (slopes, ids) = build(Some(&Paint::Slopes(false)));
        assert_eq!(graded.samples(), slopes.samples());
        assert_eq!(ids.unwrap().len(), 256 * 256);
        #[cfg(feature = "worldcover")]
        {
            let painted = Paint::Cached {
                root: root.clone(),
                fold: true,
                lanes: 2,
            };
            let (cover, ids) = build(Some(&painted));
            assert_eq!(graded.samples(), cover.samples());
            assert_eq!(ids.unwrap().len(), 256 * 256);
        }
        assert!(matches!(
            cache.road_block(&anchor, center, 1., 256, &|| true, None, &store),
            Err(Error::Cancelled)
        ));
        let tile = raw.join("8192/8192.mvt");
        let before = fs::read(&tile).unwrap();
        fs::write(&tile, [0x1f, 0x8b, 0x00]).unwrap();
        assert_eq!(plain.samples(), build(None).0.samples());
        fs::write(&tile, before).unwrap();
        assert_eq!(graded.samples(), build(None).0.samples());
        fs::remove_dir_all(root).unwrap();
    }
}
