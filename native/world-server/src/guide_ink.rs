//! Sign lettering and shield geometry. The host loads the glyph atlas once.
use std::collections::HashMap;

pub type Point = [f64; 3];
pub type Pair = [f64; 2];
pub type Quad = ([Point; 4], u8, [(f64, f64); 4]);
pub type Label = (String, f64, f64, f64, f64);
pub type Fraction = (Label, Label, [Point; 4], Label);
pub type Triangle = ([Point; 3], u8);
pub type Shield = (Vec<([Point; 4], u8)>, Vec<Triangle>);

pub struct Glyph {
    pub advance: f64,
    pub bounds: [f64; 4],
    pub uv: [f64; 4],
}
pub struct Font {
    pub cap: f64,
    pub glyphs: HashMap<char, Glyph>,
}
#[derive(Clone, Copy, PartialEq)]
pub enum Style {
    Standard,
    Mile,
    Guide,
    Black,
}
const ASPECT: f64 = 0.88;

// The source atlas uses fractional advances. Match CPython 3.12 sum,
// including compensation, without changing the per-glyph cursor updates.
fn sum(xs: impl Iterator<Item = f64>) -> f64 {
    let (mut hi, mut lo) = (0.0_f64, 0.);
    for x in xs {
        let t = hi + x;
        lo += if hi.abs() >= x.abs() {
            (hi - t) + x
        } else {
            (x - t) + hi
        };
        hi = t;
    }
    if lo != 0. && lo.is_finite() {
        hi + lo
    } else {
        hi
    }
}
impl Font {
    /// Unicode decomposition is supplied by the host's Unicode library.
    pub fn normalize(&self, value: &str, decomposed: &HashMap<char, String>) -> String {
        let mut out = String::with_capacity(value.len());
        for c in value.chars() {
            if self.glyphs.contains_key(&c) {
                out.push(c);
                continue;
            }
            match c {
                '’' | '‘' => out.push('\''),
                '–' | '—' => out.push('-'),
                '…' => out.push_str("..."),
                _ => {
                    let n = out.len();
                    if let Some(parts) = decomposed.get(&c) {
                        out.extend(parts.chars().filter(|p| self.glyphs.contains_key(p)));
                    }
                    if out.len() == n {
                        out.push('?');
                    }
                }
            }
        }
        out
    }

    fn advance(&self, value: &str, guide: bool) -> Result<f64, char> {
        let mut missing = None;
        let total = sum(value.chars().map(|c| match self.glyphs.get(&c) {
            Some(g) if guide => g.advance / self.cap,
            Some(g) => g.advance,
            None => {
                missing.get_or_insert(c);
                0.
            }
        }));
        match missing {
            Some(c) => Err(c),
            None => Ok(total),
        }
    }

    pub fn width(&self, value: &str, height: f64, guide: bool) -> Result<f64, char> {
        let a = self.advance(value, guide)?;
        Ok(if guide {
            a * height * ASPECT
        } else {
            a * height / self.cap
        })
    }

    pub fn letters(
        &self,
        value: &str,
        y: f64,
        baseline: f64,
        height: f64,
        limit: f64,
        style: Style,
    ) -> Result<Vec<Quad>, char> {
        let (mut cursor, base, sx, sy, depth, material) = match style {
            Style::Guide | Style::Black => {
                let width = self.width(value, height, true)?;
                let fit = (limit / width.max(1e-6)).min(1.);
                let scale = height * fit / self.cap;
                (
                    y - width * fit / 2.,
                    baseline + height * (1. - fit) / 2.,
                    scale * ASPECT,
                    scale,
                    0.079,
                    if style == Style::Black { 8 } else { 7 },
                )
            }
            Style::Mile | Style::Standard => {
                let advance = self.advance(value, false)?;
                let width = advance * self.cap / self.cap;
                let sy = height / self.cap;
                let sx = sy.min(limit / width.max(1e-6));
                // Tall mile marker lettering condenses horizontally only.
                (
                    y - advance * sx / 2.,
                    baseline,
                    sx,
                    if style == Style::Mile { sy } else { sx },
                    0.074,
                    3,
                )
            }
        };
        let mut out = Vec::with_capacity(value.len());
        for c in value.chars() {
            let g = &self.glyphs[&c];
            let [l, t, r, b] = g.bounds;
            if r > l && b > t {
                let (left, right) = (cursor + l * sx, cursor + r * sx);
                let (lo, hi) = (base - b * sy, base - t * sy);
                let [u, v, s, t] = g.uv;
                out.push((
                    [
                        [depth, left, lo],
                        [depth, right, lo],
                        [depth, right, hi],
                        [depth, left, hi],
                    ],
                    material,
                    [(u, v), (s, v), (s, t), (u, t)],
                ));
            }
            cursor += g.advance * sx;
        }
        Ok(out)
    }
    pub fn fraction(
        &self,
        denominator: &str,
        y: f64,
        baseline: f64,
        height: f64,
    ) -> Result<Fraction, char> {
        let word = self.width("MILE", height, true)?;
        let start = y - (0.92 + word) / 2.;
        let slash = [(0.19, -0.02), (0.23, -0.02), (0.53, 0.65), (0.49, 0.65)]
            .map(|(dy, dz)| [0.079, start + dy, baseline + dz]);
        Ok((
            ("1".into(), start + 0.12, baseline + 0.35, 0.28, 0.26),
            (
                denominator.into(),
                start + 0.55,
                baseline - 0.02,
                0.30,
                0.32,
            ),
            slash,
            (
                "MILE".into(),
                start + 0.92 + word / 2.,
                baseline + 0.06,
                height,
                word + 0.01,
            ),
        ))
    }
}

pub fn up_arrow(y: f64, bottom: f64) -> ([Point; 4], [Point; 3]) {
    let (a, b) = (y - 0.08, y + 0.08);
    (
        [
            [0.081, a, bottom],
            [0.081, b, bottom],
            [0.081, b, bottom + 0.65],
            [0.081, a, bottom + 0.65],
        ],
        [
            [0.081, y - 0.34, bottom + 0.60],
            [0.081, y + 0.34, bottom + 0.60],
            [0.081, y, bottom + 1.02],
        ],
    )
}
fn clip(points: &[Pair], level: f64, above: bool) -> Vec<Pair> {
    let mut out = Vec::new();
    let inside = |z| if above { z >= level } else { z <= level };
    for (i, &a) in points.iter().enumerate() {
        let b = points[(i + 1) % points.len()];
        if inside(a[1]) {
            out.push(a);
        }
        if inside(a[1]) != inside(b[1]) {
            let t = (level - a[1]) / (b[1] - a[1]);
            out.push(std::array::from_fn(|k| a[k] + (b[k] - a[k]) * t));
        }
    }
    out
}
fn bands(poly: &[Pair], level: f64, gap: f64, top: u8, bottom: u8) -> [(Vec<Pair>, u8); 3] {
    let low = clip(poly, level + gap, false);
    [
        (clip(poly, level + gap, true), top),
        (clip(&low, level - gap, true), 1),
        (clip(poly, level - gap, false), bottom),
    ]
}
pub fn divider(inner: &[Pair], bottom: f64) -> Vec<Triangle> {
    let mut out = Vec::new();
    for (part, mat) in bands(inner, bottom + 0.49, 0.008, 6, 6) {
        for i in 2..part.len() {
            out.push((
                [part[0], part[i - 1], part[i]].map(|[y, z]| [0.05, y, z]),
                mat,
            ));
        }
    }
    out
}
const MILE: &[Pair] = &[
    [-0.48, 0.83],
    [-0.5, 0.66],
    [-0.47, 0.48],
    [-0.39, 0.29],
    [-0.24, 0.13],
    [0.0, 0.0],
    [0.24, 0.13],
    [0.39, 0.29],
    [0.47, 0.48],
    [0.5, 0.66],
    [0.48, 0.83],
    [0.42, 1.0],
    [0.22, 0.96],
    [0.0, 0.97],
    [-0.22, 0.96],
    [-0.42, 1.0],
];
const INTERSTATE: &[Pair] = &[
    [-0.49, 0.8],
    [-0.5, 0.64],
    [-0.45, 0.43],
    [-0.32, 0.2],
    [0.0, 0.0],
    [0.32, 0.2],
    [0.45, 0.43],
    [0.5, 0.64],
    [0.49, 0.8],
    [0.43, 1.0],
    [0.23, 0.96],
    [0.0, 0.97],
    [-0.23, 0.96],
    [-0.43, 1.0],
];
const US: &[Pair] = &[
    [-0.43, 0.72],
    [-0.42, 0.62],
    [-0.45, 0.49],
    [-0.48, 0.37],
    [-0.48, 0.27],
    [-0.44, 0.18],
    [-0.36, 0.12],
    [-0.23, 0.08],
    [-0.1, 0.05],
    [0.0, 0.0],
    [0.1, 0.05],
    [0.23, 0.08],
    [0.36, 0.12],
    [0.44, 0.18],
    [0.48, 0.27],
    [0.48, 0.37],
    [0.45, 0.49],
    [0.42, 0.62],
    [0.43, 0.72],
    [0.5, 0.84],
    [0.32, 1.0],
    [0.23, 0.96],
    [0.12, 0.94],
    [0.0, 1.0],
    [-0.12, 0.94],
    [-0.23, 0.96],
    [-0.32, 1.0],
    [-0.5, 0.84],
];
const MI: &[Pair] = &[[0.0, 0.0], [0.5, 0.5], [0.0, 1.0], [-0.5, 0.5]];
const CA: &[Pair] = &[
    [0.0, 0.0],
    [0.32, 0.02],
    [0.46, 0.07],
    [0.5, 0.14],
    [0.5, 0.42],
    [0.46, 0.62],
    [0.37, 0.78],
    [0.22, 0.91],
    [0.0, 1.0],
    [-0.22, 0.91],
    [-0.37, 0.78],
    [-0.46, 0.62],
    [-0.5, 0.42],
    [-0.5, 0.14],
    [-0.46, 0.07],
    [-0.32, 0.02],
];

/// Star-shaped fallback shields use a centre fan. Profile artwork is
/// triangulated separately and never passes through this path.
pub fn shield(kind: &str, state: &str, y: f64, bottom: f64, w: f64, h: f64, mile: bool) -> Shield {
    let circle;
    let contour = match (mile, kind, state) {
        (true, _, _) => MILE,
        (_, "interstate", _) => INTERSTATE,
        (_, "us", _) => US,
        (_, _, "MI") => MI,
        (_, _, "CA") => CA,
        _ => {
            circle = std::array::from_fn::<_, 48, _>(|i| {
                let t = i as f64 * (std::f64::consts::TAU / 48.);
                [0.49 * libm::cos(t), 0.5 + 0.49 * libm::sin(t)]
            });
            &circle
        }
    };
    let (mid, inset, depth) = if mile {
        (0.53, 0.028, 0.063)
    } else {
        (0.5, 0.055, 0.067)
    };
    let at = |[x, z]: Pair| [depth, x, z];
    let outer = |i: usize| [contour[i][0] * w + y, contour[i][1] * h + bottom];
    let inner: Vec<_> = contour
        .iter()
        .map(|[x, z]| {
            [
                x * (w - inset) + y,
                (z - mid) * (h - inset) + (bottom + h * mid),
            ]
        })
        .collect();
    let mut border = Vec::with_capacity(inner.len());
    for i in 0..inner.len() {
        let j = (i + 1) % inner.len();
        border.push((
            [outer(i), outer(j), inner[j], inner[i]].map(at),
            if mile || kind == "interstate" { 1 } else { 6 },
        ));
    }
    let mut faces = Vec::new();
    let mut fan = |poly: &[Pair], mat| {
        if poly.is_empty() {
            return;
        }
        let mut centre = [0.; 2];
        for &[x, z] in poly {
            centre[0] += x;
            centre[1] += z;
        }
        let centre = centre.map(|v| v / poly.len() as f64);
        for (i, &a) in poly.iter().enumerate() {
            faces.push(([centre, a, poly[(i + 1) % poly.len()]].map(at), mat));
        }
    };
    if mile {
        for (poly, mat) in bands(&inner, bottom + h * 0.73, 0.006, 5, 6) {
            fan(&poly, mat);
        }
    } else if kind == "interstate" {
        let level = bottom + h * 0.72;
        fan(&clip(&inner, level, true), 5);
        fan(&clip(&inner, level, false), 4);
    } else {
        fan(&inner, 1);
    }
    (border, faces)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn atlas() -> Font {
        let glyph = Glyph {
            advance: 4.,
            bounds: [0., -4., 4., 0.],
            uv: [0., 0., 1., 1.],
        };
        Font {
            cap: 4.,
            glyphs: HashMap::from([('A', glyph)]),
        }
    }
    #[test]
    fn advances_are_compensated() {
        assert_eq!(sum([1e16, 1., 1.].into_iter()), 1e16 + 2.);
        assert_eq!(
            atlas().normalize("A…áÁ", &HashMap::from([('Á', "A\u{301}".into())])),
            "A...?A"
        );
        assert_eq!(atlas().width("AX", 1., true), Err('X'));
    }
    #[test]
    fn horizontal_fit_preserves_mile_height() {
        for (style, top) in [(Style::Mile, 4.), (Style::Standard, 1.)] {
            let q = atlas().letters("AA", 0., 0., 4., 2., style).unwrap();
            assert_eq!(q.len(), 2);
            assert_eq!(q[0].0[3], [0.074, -1., top]);
        }
        assert!(atlas()
            .letters("", 0., 0., 1., 2., Style::Guide)
            .unwrap()
            .is_empty());
    }
    #[test]
    fn inclusive_dividers() {
        let p = [[0., 0.], [1., 0.], [1., 1.], [0., 1.]];
        let faces = divider(&p, 0.);
        assert_eq!(
            faces.iter().map(|x| x.1).collect::<Vec<_>>(),
            [6, 6, 1, 1, 6, 6]
        );
        assert!(divider(&[], 0.).is_empty());
        assert_eq!(clip(&p, 0., true), p);
    }
    #[test]
    fn distinct_shield_layers() {
        let (b, f) = shield("interstate", "", 0., 0., 1., 1., false);
        assert_eq!(b.len(), 14);
        assert!(b.iter().all(|q| q.1 == 1));
        assert_eq!(f.len(), 18);
        for (p, mat) in f {
            assert!(p
                .iter()
                .all(|v| if mat == 5 { v[2] >= 0.72 } else { v[2] <= 0.72 }));
        }
        let (b, f) = shield("state", "XX", 0., 0., 1., 1., false);
        assert_eq!((b.len(), f.len()), (48, 48));
    }
}
