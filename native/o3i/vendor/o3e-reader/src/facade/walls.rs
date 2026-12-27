//! Band rectangles, clipped source triangles, spandrel fills and released soups.
pub use super::elements_arch::spandrels;
use super::{
    emit::{self, Out, Tag, Vertex, NONE},
    geom2d::{area, clip, det, merge, sort_tuples, Point, Rect},
    ordinal,
    segments::{apply, triangle, Matrix, Segment, Vec3},
};
use crate::{
    error::{Code::*, Result},
    fmath::{self, js_max, js_min, js_sign},
    value::{name, Value},
};

#[derive(Clone, Copy)]
pub struct Material<'a> {
    pub key: &'a str,
    pub repeat: Point,
}
impl<'a> Material<'a> {
    pub fn read(tables: &Value, key: &'a Value) -> Result<Self> {
        let key = name(key.str()?)?;
        let repeat = tables
            .field("wall_repeat")?
            .get(key)?
            .ok_or(WallMaterial.at(0))?
            .pair()?;
        Ok(Self { key, repeat })
    }
    fn select(self, out: &mut Out) -> Result<Surface> {
        let slot = out.get(&format!("{}{}", out.constant("WALL_PREFIX")?, self.key))?;
        Ok(Surface {
            slot,
            repeat: self.repeat,
        })
    }
}
#[derive(Clone, Copy)]
struct Surface {
    slot: usize,
    repeat: Point,
}
#[derive(Clone, Copy)]
pub struct Strip<'a> {
    pub range: Point,
    pub mat: Material<'a>,
}
pub fn zone_mat<'a>(zones: &[Strip<'a>], v: f64) -> Option<Material<'a>> {
    zones
        .iter()
        .find(|z| z.range[0] <= v && v < z.range[1])
        .map(|z| z.mat)
}
pub fn span_mat<'a>(spans: &[Strip<'a>], u: f64, base: Material<'a>) -> Material<'a> {
    spans
        .iter()
        .find(|s| s.range[0] <= u && u < s.range[1])
        .map_or(base, |s| s.mat)
}

fn lift(seg: &Segment, p @ [u, v]: Point) -> Result<Vec3> {
    for (i, f) in seg.region.faces.iter().enumerate() {
        if !(f.lo[0] <= u + 1e-6
            && f.hi[0] >= u - 1e-6
            && f.lo[1] <= v + 1e-6
            && f.hi[1] >= v - 1e-6)
        {
            continue;
        }
        let [a, b, c] = f.tri;
        let den = det(a, b, c);
        let l1 = det(a, p, c) / den;
        let l2 = det(a, b, p) / den;
        if l1 >= -1e-7 && l2 >= -1e-7 && l1 + l2 <= 1. + 1e-7 {
            return Ok(apply(seg.src.get(i).ok_or(ShellCounts.at(0))?.affine(), p));
        }
    }
    Ok(seg.world([u, v, 0.]))
}
fn sorted_set(values: impl Iterator<Item = f64>) -> Result<Vec<f64>> {
    let mut keys: Vec<_> = values.map(|v| [if v == 0. { 0. } else { v }]).collect();
    sort_tuples(&mut keys)?;
    keys.dedup();
    Ok(keys.into_iter().map(|[v]| v).collect())
}
fn usable(p: &[Point]) -> bool {
    !(p.len() < 3 || area(p).abs() < 1e-7)
}

pub struct Wall<'a> {
    pub index: u32,
    pub seg: &'a Segment,
    pub base: Material<'a>,
    pub zones: &'a [Strip<'a>],
    pub spans: &'a [Strip<'a>],
}
impl Wall<'_> {
    fn one(
        &self,
        out: &mut Out,
        tag: Tag,
        surface: Surface,
        poly: &[Point],
        aff: Option<Matrix>,
    ) -> Result<()> {
        if !usable(poly) {
            return Ok(());
        }
        let [ru, rv] = surface.repeat;
        let n = self.seg.world_n([0., 0., 1.]);
        let mut vertices = Vec::new();
        for &p @ [u, v] in poly {
            let xyz = match aff {
                Some(m) => apply(m, p),
                None => lift(self.seg, p)?,
            };
            vertices.push(Vertex {
                p: xyz,
                n,
                uv: [(u + self.seg.phase) / ru, v / rv],
            });
        }
        out.append(surface.slot, tag, false, vertices.into_iter())
    }
    pub fn pieces(
        &self,
        out: &mut Out,
        mut holes: Vec<Rect>,
        extra: &[Rect],
        fills: &[Vec<Point>],
    ) -> Result<()> {
        let reg = &self.seg.region;
        let [u0, u1, v0, v1] = reg.bounds;
        holes.extend(extra.iter().filter(|h| h[0] < u1 && h[1] > u0));
        let mut vs = sorted_set(
            [v0, v1]
                .into_iter()
                .chain(holes.iter().flat_map(|h| [h[2], h[3]]))
                .chain(self.zones.iter().flat_map(|z| z.range)),
        )?;
        vs.retain(|&v| v0 <= v && v <= v1);
        let default = self.base.select(out)?;
        let cuts = sorted_set(self.spans.iter().flat_map(|s| s.range))?;
        let mut edges = vec![-1e9];
        edges.extend(cuts);
        edges.push(1e9);
        let emit = |out: &mut Out, part, surface, poly: &[Point], aff| -> Result<()> {
            if edges.len() == 2 {
                return self.one(out, Tag::wall(self.index, part, 0), surface, poly, aff);
            }
            for edge in edges.windows(2) {
                let &[a, b] = edge else {
                    return Err(Count.at(0));
                };
                let p = clip(&clip(poly, false, a, true), false, b, false);
                if !usable(&p) {
                    continue;
                }
                let (mut su, mut sv) = (0., 0.);
                for [u, v] in &p {
                    su += u;
                    sv += v;
                }
                let n = f64::from(ordinal(p.len())?);
                let (sub, m) = match zone_mat(self.zones, sv / n) {
                    Some(z) => (1, z),
                    None => (2, span_mat(self.spans, su / n, self.base)),
                };
                let selected = m.select(out)?;
                self.one(out, Tag::wall(self.index, part, sub), selected, &p, aff)?;
            }
            Ok(())
        };
        for pair in vs.windows(2) {
            let &[va, vb] = pair else {
                return Err(Count.at(0));
            };
            if vb - va < 1e-6 {
                continue;
            }
            let band = if self.zones.is_empty() {
                default
            } else {
                zone_mat(self.zones, 0.5 * (va + vb))
                    .unwrap_or(self.base)
                    .select(out)?
            };
            let mut hs: Vec<_> = holes
                .iter()
                .filter(|h| h[2] <= va + 1e-9 && h[3] >= vb - 1e-9)
                .map(|h| [h[0], h[1]])
                .collect();
            let mut spans = reg.band_spans(va, vb)?;
            sort_tuples(&mut hs)?;
            for &[a, b] in &spans {
                let mut cur = a;
                let mut rect =
                    |x, y| emit(out, 1, band, &[[x, va], [y, va], [y, vb], [x, vb]], None);
                for &[c, e] in &hs {
                    if e <= cur || c >= b {
                        continue;
                    }
                    if c > cur {
                        rect(cur, c)?;
                    }
                    cur = js_max(cur, e);
                }
                if b > cur {
                    rect(cur, b)?;
                }
            }
            spans.extend(hs);
            let mut gaps = Vec::new();
            let mut cur = -1e9;
            for [a, b] in merge(spans, 0.)? {
                if a > cur {
                    gaps.push([cur, a]);
                }
                cur = js_max(cur, b);
            }
            gaps.push([cur, 1e9]);
            for (i, face) in reg.faces.iter().enumerate() {
                if !(face.lo[1] < vb && face.hi[1] > va) {
                    continue;
                }
                let p = clip(&clip(&face.tri, true, va, true), true, vb, false);
                if p.len() < 3 {
                    continue;
                }
                let aff = self.seg.src.get(i).ok_or(ShellCounts.at(0))?.affine();
                let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
                for &[u, _] in &p {
                    lo = js_min(lo, u);
                    hi = js_max(hi, u);
                }
                for &[a, b] in &gaps {
                    if b <= lo || a >= hi {
                        continue;
                    }
                    emit(
                        out,
                        2,
                        band,
                        &clip(&clip(&p, false, a, true), false, b, false),
                        Some(aff),
                    )?;
                }
            }
        }
        for poly in fills {
            let mut sv = 0.;
            for p in poly {
                sv += p[1];
            }
            let m = zone_mat(self.zones, sv / f64::from(ordinal(poly.len())?)).unwrap_or(self.base);
            let selected = m.select(out)?;
            emit(out, 3, selected, poly, None)?;
        }
        Ok(())
    }
}

pub fn soup(out: &mut Out, part: u8, mat: &str, raw: &[f64], [ru, rv]: Point) -> Result<()> {
    if raw.is_empty() {
        return Ok(());
    }
    if raw.len() > 3 << 20 {
        return Err(Budget.at(0));
    }
    let mut vertices = Vec::new();
    for chunk in raw.chunks(9) {
        let c = triangle(chunk)?;
        let [x, y, z] = emit::normal(c);
        let len = js_max(fmath::sqrt(x * x + y * y + z * z), 1e-18);
        let n = [x / len, y / len, z / len];
        let axis = emit::dominant(n);
        for p in c {
            let [u, v] = match axis {
                2 => [p[0], p[1]],
                0 => [p[1] * js_sign(n[0]), p[2]],
                _ => [-p[0] * js_sign(n[1]), p[2]],
            };
            vertices.push(Vertex {
                p,
                n,
                uv: [u / ru, v / rv],
            });
        }
    }
    let slot = out.get(mat)?;
    out.append(slot, Tag::wall(NONE, part, 0), true, vertices.into_iter())
}
