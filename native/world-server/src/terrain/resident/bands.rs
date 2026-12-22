//! Parallelize the expensive geographic transforms. Only the owner reads
//! the WorldCover cache and consumes rows, in exactly the original lattice order.
use super::{block_lattice, column, Block, Compact, Error, Frame, Tiles, SIDE};
use crate::terrain::cover::Warp;
use std::{sync::mpsc, thread};

const ROWS: usize = 8;

#[derive(Default)]
struct Band {
    points: Vec<[f64; 4]>,
    heights: Vec<f64>,
}

impl Tiles<'_> {
    /// Up to three lanes, including this caller. Keep the longitude
    /// reference of the first point for every row, even at the seam.
    #[allow(clippy::too_many_arguments)]
    pub fn cover_block(
        &self,
        frame: &Frame,
        center: (f64, f64),
        square: f64,
        size: usize,
        q: f64,
        lanes: usize,
        cancel: impl Fn() -> bool + Sync,
        point: impl FnMut(f64, f64, f64, f64),
        mut row: impl FnMut(&[f64]),
    ) -> Result<Block, Error> {
        let (grid, (x, y)) = block_lattice(center, square, size, q)?;
        let axis = |start| grid.axis(start, size).map_err(|_| Error::InvalidGrid);
        let mut values = Compact::new(size * size);
        self.cover_rows(frame, &axis(x)?, &axis(y)?, lanes, cancel, point, |zs| {
            row(zs);
            values.extend(zs);
        })?;
        values.finish(size, q)
    }

    // Share projection with provisional roads. A graded block keeps exact
    // heights until after flattening and must not also build Compact codes.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn cover_rows(
        &self,
        frame: &Frame,
        xs: &[f64],
        ys: &[f64],
        lanes: usize,
        cancel: impl Fn() -> bool + Sync,
        mut point: impl FnMut(f64, f64, f64, f64),
        mut row: impl FnMut(&[f64]),
    ) -> Result<(), Error> {
        let size = xs.len();
        if lanes <= 1 || size < 256 {
            let mut warp = Warp::default();
            let mut first = None;
            return self.project_rows(
                frame,
                xs,
                ys,
                &cancel,
                |x| *first.get_or_insert(x),
                |lat, lon| {
                    let (a, b) = warp.sample(lat, lon);
                    point(lat, lon, a, b);
                },
                row,
            );
        }
        let lanes = lanes.min(3);
        let first = column(
            frame.coordinates(xs[0], ys[0]).1,
            (self.count * SIDE as i64) as f64,
        );
        let mut bands: Vec<_> = (0..lanes)
            .map(|_| Band {
                points: Vec::with_capacity(size * ROWS),
                heights: Vec::with_capacity(size * ROWS),
            })
            .collect();
        let project = |out: &mut Band, lines: &[f64]| {
            let mut warp = Warp::default();
            out.points.clear();
            out.heights.clear();
            self.project_rows(
                frame,
                xs,
                lines,
                &cancel,
                |_| first,
                |lat, lon| {
                    let (a, b) = warp.sample(lat, lon);
                    out.points.push([lat, lon, a, b]);
                },
                |zs| out.heights.extend_from_slice(zs),
            )
        };
        let mut consume = |band: &Band| -> Result<(), Error> {
            for (points, zs) in band
                .points
                .chunks_exact(size)
                .zip(band.heights.chunks_exact(size))
            {
                if cancel() {
                    return Err(Error::Cancelled);
                }
                for &[lat, lon, a, b] in points {
                    point(lat, lon, a, b);
                }
                row(zs);
            }
            Ok(())
        };

        thread::scope(|scope| -> Result<(), Error> {
            // A helper lives for this block only. Its single buffer moves
            // back and forth. No second band can be queued behind it.
            let mut handles = Vec::with_capacity(lanes - 1);
            let mut channels = Vec::with_capacity(lanes - 1);
            for _ in 1..lanes {
                let (send, work) = mpsc::sync_channel::<(Band, &[f64])>(1);
                let (done, recv) = mpsc::sync_channel(1);
                let project = &project;
                let worker = thread::Builder::new()
                    .name("bnge-projection".into())
                    .spawn_scoped(scope, move || {
                        while let Ok((mut band, rows)) = work.recv() {
                            let result = project(&mut band, rows).map(|_| band);
                            if done.send(result).is_err() {
                                break;
                            }
                        }
                    });
                // Unavailable helper slots fall back to the owner.
                if let Ok(handle) = worker {
                    handles.push(handle);
                    channels.push((send, recv));
                }
            }
            let result = (|| {
                for group in ys.chunks(ROWS * lanes) {
                    if cancel() {
                        return Err(Error::Cancelled);
                    }
                    for ((band, lines), (send, _)) in bands[1..]
                        .iter_mut()
                        .zip(group.chunks(ROWS).skip(1))
                        .zip(&channels)
                    {
                        send.send((std::mem::take(band), lines))
                            .map_err(|_| Error::InvalidGrid)?;
                    }
                    // Consume in lattice order, including failures. The
                    // first band runs on this thread while helpers work.
                    for (i, (band, lines)) in bands.iter_mut().zip(group.chunks(ROWS)).enumerate() {
                        if i > 0 && i <= channels.len() {
                            *band = channels[i - 1].1.recv().map_err(|_| Error::InvalidGrid)??;
                        } else {
                            project(band, lines)?;
                        }
                        consume(band)?;
                    }
                }
                Ok(())
            })();
            // On early return, close both ends before joining. Join every
            // helper even if a different lane already reported an error.
            drop(channels);
            let mut outcome = result;
            for handle in handles {
                if handle.join().is_err() && outcome.is_ok() {
                    outcome = Err(Error::InvalidGrid);
                }
            }
            outcome
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn serial_and_parallel_observers_match_across_the_dateline() {
        let mut tiles = Tiles::new(14).unwrap();
        let pixels: Vec<f32> = (0..512 * 512).map(|i| ((i * 13) % 333) as f32).collect();
        for x in [16383, 0] {
            for y in [8191, 8192] {
                tiles.insert(x, y, &pixels).unwrap();
            }
        }
        let frame = Frame::new(0., -180., 0.);
        let sample = |lanes| {
            let mut coords = Vec::new();
            let mut heights = Vec::new();
            let b = tiles
                .cover_block(
                    &frame,
                    (0., 0.),
                    2.,
                    256,
                    1. / 1024.,
                    lanes,
                    || false,
                    |a, b, c, d| coords.push([a, b, c, d].map(f64::to_bits)),
                    |r| heights.extend(r.iter().map(|f| f.to_bits())),
                )
                .unwrap();
            (coords, heights, b.samples().to_vec())
        };
        let reference = sample(1);
        assert!(reference == sample(2));
        assert!(reference == sample(3));
        // Stop after one delivered row, with helpers still handling the group.
        let rows = std::sync::atomic::AtomicUsize::new(0);
        let order = std::sync::atomic::Ordering::Relaxed;
        let interrupted = tiles.cover_block(
            &frame,
            (0., 0.),
            2.,
            256,
            1. / 1024.,
            3,
            || rows.load(order) > 0,
            |_, _, _, _| {},
            |_| {
                rows.fetch_add(1, order);
            },
        );
        assert!(matches!(interrupted, Err(Error::Cancelled)));
        assert_eq!(rows.load(order), 1);
        let cancelled = tiles.cover_block(
            &frame,
            (0., 0.),
            1.,
            256,
            1. / 1024.,
            3,
            || true,
            |_, _, _, _| panic!(),
            |_| panic!(),
        );
        assert!(matches!(cancelled, Err(Error::Cancelled)));
    }

    #[test]
    fn missing_tiles_preserve_the_first_serial_error() {
        let tiles = Tiles::new(14).unwrap();
        let frame = Frame::new(0., 0., 0.);
        let first = |lanes| match tiles.cover_block(
            &frame,
            (0., 0.),
            2.,
            256,
            1. / 1024.,
            lanes,
            || false,
            |_, _, _, _| {},
            |_| panic!(),
        ) {
            Err(Error::Missing { zoom, x, y }) => (zoom, x, y),
            _ => panic!("expected missing tile"),
        };
        assert_eq!(first(1), first(3));
    }
}
