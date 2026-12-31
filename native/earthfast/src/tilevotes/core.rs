//! Combine per-player screen sizes in connection order. Positions are the
//! identity here: two requests for one key can have different photo limits.
#[derive(Clone, Copy, Debug)]
enum Choice {
    Unseen,
    Best(i64),
    Final(i64),
}

struct Tile {
    global: bool,
    full: i64,
    limit: i64,
    choice: Choice,
}

pub struct Votes {
    tiles: Vec<Tile>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Length,
    Index,
}

impl Votes {
    pub fn new(full: &[i64], limits: &[i64], global: &[bool]) -> Result<Self, Error> {
        if full.len() != limits.len() || full.len() != global.len() {
            return Err(Error::Length);
        }
        let tiles = (0..full.len())
            .map(|i| Tile {
                global: global[i],
                full: full[i],
                limit: limits[i],
                choice: Choice::Unseen,
            })
            .collect();
        Ok(Self { tiles })
    }

    /// Only these positions can still need a screen query for this observer.
    pub fn pending(&self, same_anchor: bool) -> Vec<usize> {
        self.tiles
            .iter()
            .enumerate()
            .filter_map(|(i, t)| {
                let eligible = (same_anchor || t.global) && !matches!(t.choice, Choice::Final(_));
                eligible.then_some(i)
            })
            .collect()
    }

    /// Apply only the positions wanted by this observer. A missing set fixes
    /// those positions at their normal width, even after a smaller vote.
    /// A set returning fewer answers only votes on its corresponding prefix.
    pub fn observe(&mut self, positions: &[usize], widths: Option<&[i64]>) -> Result<(), Error> {
        if positions.iter().any(|&i| i >= self.tiles.len()) {
            return Err(Error::Index);
        }
        for (q, &i) in positions.iter().enumerate() {
            let tile = &mut self.tiles[i];
            if matches!(tile.choice, Choice::Final(_)) {
                continue;
            }
            let Some(values) = widths else {
                tile.choice = Choice::Final(tile.full);
                continue;
            };
            let Some(&px) = values.get(q) else {
                break;
            };
            tile.choice = if px >= tile.limit {
                Choice::Final(tile.limit)
            } else if let Choice::Best(old) = tile.choice {
                Choice::Best(old.max(px))
            } else {
                Choice::Best(px)
            };
        }
        Ok(())
    }

    pub fn widths(&self) -> Vec<i64> {
        self.tiles
            .iter()
            .map(|t| match t.choice {
                Choice::Unseen => t.full,
                Choice::Best(px) | Choice::Final(px) => px,
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn batch() -> Votes {
        Votes::new(&[512, 256, 512], &[1024, 512, 2048], &[false, true, true]).unwrap()
    }

    #[test]
    fn anchor_scope_and_unseen_defaults() {
        let v = batch();
        assert_eq!(v.pending(false), [1, 2]);
        assert_eq!(v.pending(true), [0, 1, 2]);
        assert_eq!(v.widths(), [512, 256, 512]);
    }

    #[test]
    fn missing_before_and_after_saturation() {
        let mut v = batch();
        v.observe(&[0, 1, 2], Some(&[128, 512, 4096])).unwrap();
        assert_eq!(v.pending(true), [0]);
        v.observe(&[0, 1, 2], None).unwrap();
        v.observe(&[0], Some(&[1024])).unwrap();
        assert!(v.pending(true).is_empty());
        assert_eq!(v.widths(), [512, 512, 2048]);
    }

    #[test]
    fn partial_replies_and_distinct_positions() {
        let mut v = batch();
        v.observe(&[2, 0, 1], Some(&[640, 256])).unwrap();
        v.observe(&[2, 0], Some(&[400, 768, 999])).unwrap();
        assert_eq!(v.widths(), [768, 256, 640]);
        assert_eq!(v.pending(true), [0, 1, 2]);
    }

    #[test]
    fn reject_bad_shape_and_indices_before_mutation() {
        assert!(matches!(Votes::new(&[1], &[], &[true]), Err(Error::Length)));
        let mut v = batch();
        assert_eq!(v.observe(&[0, 3], None), Err(Error::Index));
        assert_eq!(v.pending(true), [0, 1, 2]);
        assert!(Votes::new(&[], &[], &[]).unwrap().widths().is_empty());
    }
}
