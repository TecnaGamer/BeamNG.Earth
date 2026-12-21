//! Vegetation jitter and placement. Process candidates in row-major order
//! and preserve the request order for every external raster lookup.

#[inline]
pub fn uniform(i: u64, j: u64, salt: u64) -> f64 {
    let mut x =
        i.wrapping_mul(0x9E3779B97F4A7C15) ^ j.wrapping_add(salt).wrapping_mul(0xC2B2AE3D27D4EB4F);
    x ^= x >> 31;
    x = x.wrapping_mul(0xBF58476D1CE4E5B9);
    x ^= x >> 29;
    (x >> 11) as f64 / ((1u64 << 53) as f64)
}

/// Square dilation with one active-row count per column. O(width * height)
/// independent of the radius, without repeating whole-mask shifts.
pub fn dilate(input: &[bool], w: usize, r: usize) -> Vec<bool> {
    if w == 0 || input.is_empty() || r == 0 {
        return input.to_vec();
    }
    let h = input.len() / w;
    let r = r.min(h.max(w));
    let mut cols = vec![0usize; w];
    let mut out = vec![false; input.len()];
    for y in 0..r.min(h) {
        for x in 0..w {
            cols[x] += usize::from(input[y * w + x]);
        }
    }
    for y in 0..h {
        if y + r < h {
            for x in 0..w {
                cols[x] += usize::from(input[(y + r) * w + x]);
            }
        }
        if y > r {
            for x in 0..w {
                cols[x] -= usize::from(input[(y - r - 1) * w + x]);
            }
        }
        let mut count = cols[..r.min(w)].iter().sum::<usize>();
        for x in 0..w {
            if x + r < w {
                count += cols[x + r];
            }
            if x > r {
                count -= cols[x - r - 1];
            }
            out[y * w + x] = count > 0;
        }
    }
    out
}

#[derive(Clone, Copy)]
pub struct Cell(pub i64, pub i64);

impl Cell {
    #[inline]
    pub fn rand(self, salt: u64) -> f64 {
        uniform(self.0 as u64, self.1 as u64, salt)
    }
}

#[derive(Default)]
pub struct Grid {
    pub cells: Vec<Cell>,
    pub x: Vec<f64>,
    pub y: Vec<f64>,
}

pub struct Canopy<'a> {
    pub transform: [f64; 4],
    pub width: usize,
    pub height: usize,
    pub mask: &'a [bool],
    pub heights: &'a [f32],
    pub ground: Option<&'a [u8]>,
}

impl Canopy<'_> {
    #[inline]
    fn index(&self, x: f64, y: f64) -> Option<usize> {
        let [x0, y0, dx, dy] = self.transform;
        let c = (x - x0) / dx;
        let r = (y0 - y) / dy;
        if c >= 0. && c < self.width as f64 && r >= 0. && r < self.height as f64 {
            Some(r as usize * self.width + c as usize)
        } else {
            None
        }
    }
}

pub struct Rules {
    pub cover: [u8; 6],  // tree, bare, shrub, grass, moss, built
    pub ground: [u8; 3], // sandy, ice, rocky
    pub understory: u8,
    pub bush_min: f32,
    pub tree_min: f32,
    pub edge_p: f64,
    pub probability: [(f64, f64); 256],
}

impl Grid {
    /// Unlike normal scatter, the forest edge lookup must see only the
    /// thinned candidates under canopy in the road band.
    pub fn generate(
        bounds: [f64; 4],
        step: f64,
        edge: bool,
        raster: &Canopy<'_>,
        rules: &Rules,
    ) -> Option<Self> {
        let [x0, y0, x1, y1] = bounds;
        if !(step.is_finite() && step > 0.) || !bounds.iter().all(|x| x.is_finite()) {
            return None;
        }
        let i0 = (x0 / step).floor() as i64;
        let i1 = (x1 / step).ceil() as i64;
        let j0 = (y0 / step).floor() as i64;
        let j1 = (y1 / step).ceil() as i64;
        if i1 <= i0 || j1 <= j0 {
            return Some(Self::default());
        }
        let n = usize::try_from(i1.checked_sub(i0)?.checked_mul(j1.checked_sub(j0)?)?).ok()?;
        let mut out = Self::default();
        if !edge {
            out.x.try_reserve_exact(n).ok()?;
            out.y.try_reserve_exact(n).ok()?;
            out.cells.try_reserve_exact(n).ok()?;
        }
        let salt = if edge { 21 } else { 11 };
        for j in j0..j1 {
            for i in i0..i1 {
                let cell = Cell(i, j);
                if edge && cell.rand(23) >= rules.edge_p {
                    continue;
                }
                let x = (i as f64 + cell.rand(salt)) * step;
                let y = (j as f64 + cell.rand(salt + 1)) * step;
                if x < x0 || x >= x1 || y < y0 || y >= y1 {
                    continue;
                }
                if edge {
                    let Some(id) = raster.index(x, y) else {
                        continue;
                    };
                    if !(raster.mask[id] && raster.heights[id] >= rules.tree_min) {
                        continue;
                    }
                }
                out.cells.push(cell);
                out.x.push(x);
                out.y.push(y);
            }
        }
        Some(out)
    }
}

#[derive(Clone, Copy)]
pub struct Pick {
    pub index: usize,
    pub class: u8,
    pub rock: bool,
    near: Option<usize>,
}

#[derive(Default)]
pub struct Plan {
    pub keep: Vec<Pick>,
    pub bare: Vec<usize>,
}

impl Plan {
    pub fn choose(
        cells: &[Cell],
        x: &[f64],
        y: &[f64],
        classes: &[u8],
        raster: &Canopy<'_>,
        rules: &Rules,
        edge: bool,
    ) -> Self {
        let [tree, bare, shrub, _, moss, _] = rules.cover;
        let [sand, ice, rocky] = rules.ground;
        let mut plan = Self::default();
        for (i, &raw) in classes.iter().enumerate() {
            if edge {
                if raw == tree {
                    plan.keep.push(Pick {
                        index: i,
                        class: raw,
                        rock: false,
                        near: None,
                    });
                }
                continue;
            }
            let Some(k) = raster.index(x[i], y[i]) else {
                continue;
            };
            if raster.mask[k] {
                continue;
            }
            let mut class = raw;
            if let Some(ground) = raster.ground {
                let code = ground[k];
                if code == sand || code == ice {
                    continue;
                }
                // Mapped bare rock overrides sparse cover, but not forests.
                if code == rocky && (class == bare || class == shrub || class == moss) {
                    class = bare;
                }
            }
            if !(raster.heights[k] < rules.bush_min || class == rules.understory) {
                continue;
            }
            // Probe all bare points, including those that later fail the
            // probability draw. Raster callbacks are ordered and observable.
            let near = if class == bare {
                plan.bare.push(i);
                Some(plan.bare.len() - 1)
            } else {
                None
            };
            let (pb, pr) = rules.probability[class as usize];
            let u = cells[i].rand(13);
            if u < pr || u < pr + pb {
                plan.keep.push(Pick {
                    index: i,
                    class,
                    rock: u < pr,
                    near,
                });
            }
        }
        plan
    }

    pub fn exclude_town(&mut self, built: &[u8]) {
        self.keep.retain(|p| p.near.is_none_or(|i| built[i] < 2));
    }

    pub fn beach(&self, rules: &Rules) -> Vec<usize> {
        let [_, bare, _, grass, _, _] = rules.cover;
        self.keep
            .iter()
            .enumerate()
            .filter_map(|(k, p)| (p.class == bare || p.class == grass).then_some(k))
            .collect()
    }

    pub fn rocks(&self, rules: &Rules) -> Vec<usize> {
        self.keep
            .iter()
            .enumerate()
            .filter_map(|(k, p)| (p.rock && p.class == rules.cover[1]).then_some(k))
            .collect()
    }

    pub fn reject(&mut self, indices: &[usize], mut remove: impl FnMut(usize, Pick) -> bool) {
        let mut k = 0;
        let mut i = 0;
        self.keep.retain(|p| {
            let mut keep = true;
            if indices.get(k) == Some(&i) {
                keep = !remove(k, *p);
                k += 1;
            }
            i += 1;
            keep
        });
    }

    pub fn slope(&mut self, cells: &[Cell], indices: &[usize], slope: &[f64], [lo, hi]: [f64; 2]) {
        self.reject(indices, |k, p| {
            let chance = ((slope[k] - lo) / (hi - lo)).clamp(0., 1.);
            // A missing slope sample fails the comparison too.
            chance.is_nan() || cells[p.index].rand(19) >= chance
        });
    }
}

#[derive(Default)]
pub struct Items {
    pub lon: Vec<f64>,
    pub lat: Vec<f64>,
    pub class: Vec<u8>,
    pub size: Vec<f64>,
    pub kind: Vec<u8>,
    pub rank: Vec<f32>,
    pub yaw: Vec<f32>,
    pub scale: Vec<f32>,
    pub region: Vec<f64>,
    pub nz: Vec<f64>,
}

impl Items {
    pub fn make(
        plan: &Plan,
        cells: &[Cell],
        lon: &[f64],
        lat: &[f64],
        edge: bool,
        [bush, rock]: [u8; 2],
    ) -> Self {
        let n = plan.keep.len();
        let mut items = Self {
            lon: Vec::with_capacity(n),
            lat: Vec::with_capacity(n),
            class: Vec::with_capacity(n),
            size: Vec::with_capacity(n),
            kind: Vec::with_capacity(n),
            rank: Vec::with_capacity(n),
            yaw: Vec::with_capacity(n),
            scale: Vec::with_capacity(n),
            region: Vec::with_capacity(n),
            nz: Vec::with_capacity(n),
        };
        let (size_salt, rank_salt, region_salt) = if edge { (24, 26, 25) } else { (14, 15, 18) };
        for p in &plan.keep {
            let cell = cells[p.index];
            let u = cell.rand(size_salt);
            items.lon.push(lon[p.index]);
            items.lat.push(lat[p.index]);
            items.class.push(p.class);
            items.kind.push(if p.rock { rock } else { bush });
            items.size.push(if edge {
                1.2 + 1.8 * u
            } else {
                0.4 + 1.6 * (u * u)
            });
            items.rank.push(cell.rand(rank_salt) as f32);
            items.yaw.push((cell.rand(rank_salt + 1) * 360.) as f32);
            items
                .scale
                .push((0.8 + 0.4 * cell.rand(rank_salt + 2)) as f32);
            items.region.push(cell.rand(region_salt));
            items.nz.push(cell.rand(41));
        }
        items
    }
}
