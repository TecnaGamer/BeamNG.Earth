//! Vegetation tile selection and wire rows. Decimal rounding is done on
//! the exact binary value, as in CPython round(x, nd), not on x*10^nd.
use std::fmt::Write;

const PRECISION: [usize; 9] = [2, 2, 2, 1, 3, 1, 4, 1, 1];
const TEN: [u64; 5] = [1, 10, 100, 1000, 10000];

// For the tile's 1..=4 decimals the 53-bit significand times 5^nd fits
// in u64. Adjust the remaining power of two and round halfway to even.
fn magnitude(x: f64, nd: usize) -> u64 {
    let bits = x.to_bits();
    let exp = ((bits >> 52) & 2047) as usize;
    let shift = 1075 - exp - nd;
    if shift >= 64 {
        return 0;
    }
    let sig = (bits & ((1 << 52) - 1)) | (1 << 52);
    let scaled = sig * [1, 5, 25, 125, 625][nd];
    let half = 1u64 << (shift - 1);
    let floor = scaled >> shift;
    let tail = scaled & ((half << 1) - 1);
    floor + u64::from(tail > half || (tail == half && floor & 1 != 0))
}

fn rounded(x: f64, nd: usize) -> f64 {
    if x.abs() < 1e10 {
        (magnitude(x, nd) as f64 / TEN[nd] as f64).copysign(x)
    } else {
        format!("{x:.nd$}").parse().unwrap_or(x)
    }
}

fn decimal(out: &mut String, x: f64, nd: usize, tilt: bool) {
    if x.abs() < 1e10 {
        let v = magnitude(x, nd);
        let scale = TEN[nd];
        if x.is_sign_negative() {
            out.push('-')
        }
        let mut fraction = v % scale;
        let mut width = nd;
        while width > 1 && fraction % 10 == 0 {
            fraction /= 10;
            width -= 1
        }
        let _ = write!(out, "{}.{fraction:0width$}", v / scale);
    } else {
        let v = rounded(x, nd);
        if tilt && v.is_nan() {
            out.push_str("nan");
            return;
        }
        let _ = write!(out, "{v}");
        if v.is_finite() && v.fract() == 0. {
            out.push_str(".0")
        }
    }
}

pub fn append_row(out: &mut String, group: i64, values: &[f64]) {
    let _ = write!(out, "[{group}");
    for (i, &v) in values.iter().enumerate() {
        out.push(',');
        decimal(out, v, PRECISION[i], i >= 7);
    }
    out.push(']');
}

pub struct Columns<'a> {
    pub group: &'a [i64],
    pub base: [&'a [f64]; 7],
    pub tilt: Option<&'a [f64]>,
}
impl Columns<'_> {
    pub fn validate(&self) -> bool {
        let n = self.group.len();
        self.base.iter().all(|v| v.len() == n) && self.tilt.is_none_or(|t| t.len() == 2 * n)
    }
    fn values(&self, i: usize) -> [f64; 9] {
        let mut v = [0.; 9];
        for (dst, src) in v.iter_mut().zip(self.base) {
            *dst = src[i]
        }
        if let Some(t) = self.tilt {
            v[7] = t[i];
            v[8] = t[i + self.group.len()]
        }
        v
    }
    fn width(&self) -> usize {
        if self.tilt.is_some() {
            9
        } else {
            7
        }
    }
    pub fn json(&self) -> String {
        if self.group.is_empty() && self.tilt.is_some() {
            return "[[]]".into();
        }
        let mut out = String::with_capacity(self.group.len() * (self.width() + 1) * 7 + 2);
        out.push('[');
        for (i, &g) in self.group.iter().enumerate() {
            if i > 0 {
                out.push(',')
            }
            append_row(&mut out, g, &self.values(i)[..self.width()])
        }
        out.push(']');
        out
    }
    pub fn list_row(&self, i: usize) -> impl Iterator<Item = f64> {
        self.values(i)
            .into_iter()
            .take(self.width())
            .zip(PRECISION)
            .map(|(v, nd)| rounded(v, nd))
    }
}

pub fn flatten(text: &str) -> String {
    if text.len() <= 4 {
        return "[]".into();
    }
    let mut out = String::with_capacity(text.len());
    out.push('[');
    // The wire format is ASCII. Keep the old character slicing semantics
    // for caller-supplied text that contains non-ASCII characters.
    let mut data = if text.is_ascii() {
        &text[2..text.len() - 2]
    } else {
        let mut chars = text.chars();
        chars.nth(1);
        chars.nth_back(1);
        chars.as_str()
    };
    while let Some((row, rest)) = data.split_once("],[") {
        out.push_str(row);
        out.push(',');
        data = rest;
    }
    out.push_str(data);
    out.push(']');
    out
}

pub fn cap(groups: &[u8], rank: &[f64], clumps: &[u8], limits: [usize; 2]) -> Vec<i64> {
    let mut is_clump = [false; 256];
    for &g in clumps {
        is_clump[g as usize] = true
    }
    let mut classes = [Vec::new(), Vec::new()];
    for (i, &g) in groups.iter().enumerate() {
        classes[usize::from(is_clump[g as usize])].push(i)
    }
    let mut keep = vec![false; groups.len()];
    for (mut indices, limit) in classes.into_iter().zip(limits) {
        if indices.len() > limit {
            // Ties, including signed zero, retain the first item. As in
            // NumPy's stable ordering, any NaNs come after finite ranks.
            indices.select_nth_unstable_by(limit, |&a, &b| {
                rank[a]
                    .partial_cmp(&rank[b])
                    .unwrap_or_else(|| rank[a].is_nan().cmp(&rank[b].is_nan()))
                    .then(a.cmp(&b))
            });
            indices.truncate(limit);
        }
        for i in indices {
            keep[i] = true;
        }
    }
    keep.into_iter()
        .enumerate()
        .filter_map(|(i, yes)| yes.then_some(i as i64))
        .collect()
}

pub fn graded(
    groups: &[u8],
    z: &[f64],
    raw: &[f64],
    rocks: [u8; 2],
    clearance: f64,
) -> Option<Vec<bool>> {
    let keep = |i: usize| (z[i] - raw[i]).abs() < clearance || rocks.contains(&groups[i]);
    let first = (0..groups.len()).find(|&i| !keep(i))?;
    let mut mask = vec![true; first];
    mask.extend((first..groups.len()).map(keep));
    Some(mask)
}

pub fn used(groups: &[i64], ids: &[u8]) -> Vec<u8> {
    let mut present = [false; 256];
    for &g in groups {
        if let Ok(i) = u8::try_from(g) {
            present[i as usize] = true;
        }
    }
    ids.iter()
        .copied()
        .filter(|&g| present[g as usize])
        .collect()
}

pub fn names(mut groups: Vec<String>, ids: &[u8], used: &[i64]) -> Vec<String> {
    let have = self::used(used, ids);
    for &id in ids {
        if !have.contains(&id) {
            if let Some(name) = groups.get_mut(id as usize) {
                name.clear();
            }
        }
    }
    while groups.last().is_some_and(String::is_empty) {
        groups.pop();
    }
    groups
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn halfway_uses_the_exact_binary_value() {
        assert_eq!(rounded(2.675, 2), 2.67);
        assert_eq!(rounded(1.125, 2), 1.12);
        assert_eq!(rounded(1.375, 2), 1.38);
        assert_eq!(rounded(-0.001, 2).to_bits(), (-0.0f64).to_bits());
        assert_eq!(rounded(f64::MIN_POSITIVE, 4), 0.);
    }

    #[test]
    fn tilt_columns_have_the_same_order_in_both_formats() {
        let c = Columns {
            group: &[2],
            base: [
                &[2.675],
                &[-0.001],
                &[1.125],
                &[-90.25],
                &[1.],
                &[2.6],
                &[0.00006],
            ],
            tilt: Some(&[12.25, 5.75]),
        };
        assert!(c.validate());
        assert_eq!(
            c.json(),
            "[[2,2.67,-0.0,1.12,-90.2,1.0,2.6,0.0001,12.2,5.8]]"
        );
        assert_eq!(
            c.list_row(0).collect::<Vec<_>>(),
            [2.67, -0., 1.12, -90.2, 1., 2.6, 0.0001, 12.2, 5.8]
        );
        assert_eq!(flatten("[[1,2],[3,4]]"), "[1,2,3,4]");
        assert_eq!(flatten("[]"), "[]");
    }

    #[test]
    fn caps_keep_input_order_and_separate_clumps() {
        let ranks = [0., -0., 0.1, f64::NAN, 0.1, 0.1];
        assert_eq!(cap(&[1, 1, 2, 1, 2, 2], &ranks, &[2], [1, 2]), [0, 2, 4]);
        assert!(cap(&[1, 2], &ranks[..2], &[2], [0, 0]).is_empty());
    }

    #[test]
    fn grading_preserves_rocks_and_returns_none_when_unchanged() {
        assert_eq!(
            graded(&[0, 1], &[0., 0.], &[1.5, 1.5], [1, 2], 1.5),
            Some(vec![false, true])
        );
        assert_eq!(graded(&[0, 1], &[0., 0.], &[1.4, 1.5], [1, 2], 1.5), None);
    }

    #[test]
    fn sparse_names_preserve_numeric_indices() {
        let groups = ["a", "b", "c", "d"].map(String::from).to_vec();
        assert_eq!(names(groups, &[1, 2, 3], &[2, 2, 900]), ["a", "", "c"]);
    }
}
