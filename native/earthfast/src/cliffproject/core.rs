//! Select the distant cliff skin. The caller owns cover acquisition and edge detection.
const MIN_FACES: usize = 48;
#[derive(Debug, PartialEq)]
pub enum Error {
    Shape,
    Index(i64, usize),
    NegativeSample,
}

#[derive(Default)]
struct Slopes {
    core: usize,
    steep: usize,
}
impl Slopes {
    fn add(&mut self, up: f64) {
        self.core += usize::from(up < 1. / 3.);
        self.steep += usize::from(up < 0.5);
    }
    fn broad(&self) -> bool {
        self.core >= 8 && self.steep >= 16
    }
}

/// Some(true) selects a broad wall, Some(false) a narrow road cut.
pub fn kind(up: &[f64], step: f64) -> Option<bool> {
    let mut slopes = Slopes::default();
    for &z in up {
        slopes.add(z);
        if slopes.broad() {
            return Some(true);
        }
    }
    (step <= 4. && slopes.steep != 0).then_some(false)
}

fn index(i: i64, n: usize) -> Result<usize, Error> {
    if (i as usize) < n {
        Ok(i as usize)
    } else {
        Err(Error::Index(i, n))
    }
}

pub struct Candidates {
    pub faces: Vec<i64>,
    pub vertices: Vec<i64>,
}

/// Geographic conversion needs every corner, including zero-weight neighbours.
pub fn sample<T: Copy + Into<f64>>(
    tris: &[[i64; 3]],
    weight: &[T],
) -> Result<Option<Candidates>, Error> {
    let mut faces = Vec::new();
    let mut used = vec![false; weight.len()];
    let mut negative = false;
    for (i, face) in tris.iter().enumerate() {
        let mut corners = [0; 3];
        let mut active = false;
        for (slot, &id) in corners.iter_mut().zip(face) {
            // Array lookup accepts negative offsets. The subsequent histogram does not.
            let j = if id < 0 { id + weight.len() as i64 } else { id };
            *slot = index(j, weight.len()).map_err(|_| Error::Index(id, weight.len()))?;
            active |= weight[*slot].into() > 0.;
        }
        if active {
            faces.push(i as i64);
            negative |= face.iter().any(|&j| j < 0);
            for j in corners {
                used[j] = true;
            }
        }
    }
    if faces.len() < MIN_FACES {
        return Ok(None);
    }
    if negative {
        return Err(Error::NegativeSample);
    }
    let vertices = used
        .iter()
        .enumerate()
        .filter_map(|(i, &yes)| yes.then_some(i as i64))
        .collect();
    Ok(Some(Candidates { faces, vertices }))
}

pub struct Projection<'a> {
    pub points: &'a [[f64; 3]],
    pub tris: &'a [[i64; 3]],
    pub faces: &'a [i64],
    pub vertices: &'a [i64],
    pub up: &'a [f64],
}

impl Projection<'_> {
    /// Forest may cover a vertical wall. Other excluded classes and skirts keep photo UVs.
    pub fn labels<T: Copy + Into<f64> + Default>(
        &self,
        weight: &mut [T],
        cover: &[f64],
        broad: bool,
        allowed: &[f64; 4],
    ) -> Result<Option<Vec<i8>>, Error> {
        let n = self.points.len();
        if self.vertices.len() != cover.len() || weight.len() != n || self.up.len() != n {
            return Err(Error::Shape);
        }
        let mut eligible = vec![false; n];
        let mut slopes = Slopes::default();
        let mut strong = 0;
        for (&id, code) in self.vertices.iter().zip(cover) {
            let v = index(id, n)?;
            if allowed.contains(code) {
                eligible[v] = true;
                slopes.add(self.up[v]);
                strong += usize::from(weight[v].into() >= 0.5);
            }
        }
        if (broad && !slopes.broad()) || (!broad && (slopes.steep == 0 || strong < 8)) {
            return Ok(None);
        }
        let mut labels = vec![-1; self.tris.len()];
        for &id in self.faces {
            let i = index(id, self.tris.len())?;
            let [a, b, c] = self.tris[i];
            let (a, b, c) = (index(a, n)?, index(b, n)?, index(c, n)?);
            if eligible[a] && eligible[b] && eligible[c] {
                let [x, y, _] = self.points[a];
                let [bx, by, _] = self.points[b];
                let [cx, cy, _] = self.points[c];
                // Compare the two products directly. Subtracting first changes near ties.
                if (bx - x) * (cy - y) > (cx - x) * (by - y) + 1e-5 {
                    labels[i] = 0;
                }
            }
        }
        for (w, keep) in weight.iter_mut().zip(eligible) {
            if !keep {
                *w = T::default();
            }
        }
        Ok(Some(labels))
    }
}

pub struct Split {
    pub faces: Vec<i64>,
    pub ground: Vec<bool>,
}

pub fn split<T: Copy + Into<f64> + Default>(
    tris: &[[i64; 3]],
    labels: &[i8],
    weight: &mut [T],
    edges: &[i64],
) -> Result<Option<Split>, Error> {
    if labels.len() != tris.len() {
        return Err(Error::Shape);
    }
    let n = weight.len();
    for &j in edges {
        weight[index(j, n)?] = T::default();
    }
    let mut ground = vec![true; tris.len()];
    let mut faces = Vec::new();
    for (i, &[a, b, c]) in tris.iter().enumerate() {
        if labels[i] != 0 {
            continue;
        }
        let (a, b, c) = (index(a, n)?, index(b, n)?, index(c, n)?);
        if weight[a].into() > 0. || weight[b].into() > 0. || weight[c].into() > 0. {
            ground[i] = false;
            faces.push(i as i64);
        }
    }
    Ok((faces.len() >= MIN_FACES && faces.len() < tris.len()).then_some(Split { faces, ground }))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn slopes_and_spacing() {
        let mut up = [0.4; 16];
        up[..8].fill(0.3);
        assert_eq!(kind(&up, 16.), Some(true));
        up[0] = 1. / 3.;
        assert_eq!(kind(&up, 4.), Some(false));
        assert_eq!(kind(&up, 4.1), None);
        assert_eq!(kind(&[0.5], 2.), None);
    }
    #[test]
    fn corners_and_edges() {
        let mut w = [0., 1., 0.];
        let t = [[2, 1, 0]; 49];
        assert!(sample(&t[..47], &w).unwrap().is_none());
        assert_eq!(sample(&t, &w).unwrap().unwrap().vertices, [0, 1, 2]);
        let mut labels = [0; 49];
        assert!(split(&t, &labels, &mut w, &[]).unwrap().is_none());
        labels[0] = -1;
        let chosen = split(&t, &labels, &mut w, &[]).unwrap().unwrap();
        assert_eq!(chosen.faces.len(), 48);
        assert!(chosen.ground[0]);
        assert!(split(&t, &labels, &mut w, &[1]).unwrap().is_none());
        assert_eq!(w, [0.; 3]);
    }
    #[test]
    fn area_and_mask() {
        let mut p = [[0.; 3]; 9];
        p[1][0] = 1.;
        p[2][1] = 1e-5;
        p[3][1] = 1e-5_f64.next_up();
        let mesh = Projection {
            points: &p,
            tris: &[[0, 1, 2], [0, 1, 3], [0, 3, 1], [8, 1, 3]],
            faces: &[0, 1, 2, 3],
            vertices: &[0, 1, 2, 3, 4, 5, 6, 7],
            up: &[0.4; 9],
        };
        let mut w = [0.5; 9];
        assert_eq!(
            mesh.labels(&mut w, &[10.; 8], false, &[10., 20., 30., 60.])
                .unwrap()
                .unwrap(),
            [-1, 0, -1, -1]
        );
        assert_eq!(w[8], 0.);
    }
}
