//! The lane count a road gets: the map's, else the lane flow's where the road asks for it, else its default.
//! No Python and no NumPy in here: the native server compiles this same file (world-server's terrain/roads/junctions.rs).
use std::collections::HashMap;

/// What the lane counts read of a road.
#[derive(Clone, Copy)]
pub struct Road {
    pub highway: bool,          // roadlanes.HIGHWAYS
    pub link: bool,
    pub ring: bool,             // of a roundabout
    pub oneway: bool,
    pub count: Option<i64>,     // the ramp lane rule's, the map's or the generated one
}

type Key = (i64, i64);

/// The highways ending at one place: a ramp, and which others (one that ends here twice is still one road).
#[derive(Default)]
struct Node {
    link: bool,
    first: Option<usize>,
    more: bool,
}

/// Where the highways of a layer end. ends(i): the first and last point of road i (its first part's first ring), None
/// where it has none; asked for highways only.
pub struct Ends<F> {
    nodes: HashMap<Key, Node>,
    ends: F,
    deg: f64,
}

impl<F: Fn(usize) -> Option<[[f64; 2]; 2]>> Ends<F> {
    pub fn new(roads: &[Road], ends: F, deg: f64) -> Self {
        let mut nodes: HashMap<Key, Node> = HashMap::new();
        if roads.iter().any(|r| r.highway && r.link) {
            for (i, r) in roads.iter().enumerate().filter(|(_, r)| r.highway) {
                for q in ends(i).into_iter().flatten() {
                    let node = nodes.entry(key(q, deg)).or_default();
                    if r.link {
                        node.link = true;
                    } else if *node.first.get_or_insert(i) != i {
                        node.more = true;
                    }
                }
            }
        }
        Ends { nodes, ends, deg }
    }

    /// roads._ramp_junction: whether road i, a motorway / trunk (not a ramp), has an end meeting both a ramp's end and
    /// another through motorway / trunk's.
    pub fn junction(&self, i: usize, r: Road) -> bool {
        if !r.highway || r.link || self.nodes.is_empty() {
            return false;
        }
        (self.ends)(i).into_iter().flatten().any(|q| {
            let k = key(q, self.deg);
            let (mut ramp, mut other) = (false, false);
            for d in [(0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)] {
                if let Some(n) = self.nodes.get(&(k.0.wrapping_add(d.0), k.1.wrapping_add(d.1))) {
                    ramp |= n.link;
                    other |= n.more || n.first.is_some_and(|j| j != i);
                }
            }
            ramp && other
        })
    }
}

fn key(q: [f64; 2], deg: f64) -> Key {
    ((q[0] / deg).round_ties_even() as i64, (q[1] / deg).round_ties_even() as i64)
}

/// roads._lane_count of the roads idx. flow() gives the lane flow of a road by its index; it is asked for once, and only
/// when a road without a count needs it: any but a highway, and a highway at a ramp's junction.
pub fn lane_counts<E, F: Fn(usize) -> Option<i64>>(roads: &[Road], idx: &[usize],
                                                   ends: impl Fn(usize) -> Option<[[f64; 2]; 2]>, deg: f64,
                                                   flow: impl FnOnce() -> Result<F, E>) -> Result<Vec<Option<i64>>, E> {
    let mut at = None;
    let mut ends = Some(ends);
    let need: Vec<bool> = idx.iter().map(|&i| {
        let r = roads[i];
        r.count.is_none()
            && (!r.highway || at.get_or_insert_with(|| Ends::new(roads, ends.take().unwrap(), deg)).junction(i, r))
    }).collect();
    let flow = if need.contains(&true) { Some(flow()?) } else { None };
    Ok(idx.iter().zip(need).map(|(&i, need)| {
        let r = roads[i];
        let solved = flow.as_ref().filter(|_| need).and_then(|f| f(i));
        r.count.or(solved).or(if r.ring {
            None
        } else if r.link {
            Some(if r.oneway { 1 } else { 2 })
        } else {
            r.highway.then_some(2)
        })
    }).collect())
}
