//! Geographic colour bands shared by detailed and distant rock walls.

#[derive(Clone, Copy)]
pub enum Column<'a> {
    Single(&'a [f32]),
    Double(&'a [f64]),
}

impl Column<'_> {
    fn len(self) -> usize {
        match self {
            Self::Single(a) => a.len(),
            Self::Double(a) => a.len(),
        }
    }
    fn at(self, i: usize) -> Sample {
        match self {
            Self::Single(a) => Sample::Single(a[i]),
            Self::Double(a) => Sample::Double(a[i]),
        }
    }
}

// The input arrays can have different precision. Each product keeps the
// precision of its source until the first addition with a wider operand.
#[derive(Clone, Copy)]
enum Sample {
    Single(f32),
    Double(f64),
}
use Sample::{Double, Single};
impl Sample {
    fn value(self) -> f64 {
        match self {
            Single(x) => x.into(),
            Double(x) => x,
        }
    }
    fn dsin(self) -> Self {     // (libm's; the name tells it from the platform's sin, test_determinism)
        let s = libm::sin(self.value());
        match self {
            Single(_) => Single(s as f32),
            Double(_) => Double(s),
        }
    }
}
impl std::ops::Mul<f64> for Sample {
    type Output = Self;
    fn mul(self, a: f64) -> Self {
        match self {
            Single(x) => Single(x * a as f32),
            Double(x) => Double(x * a),
        }
    }
}
impl std::ops::Add for Sample {
    type Output = Self;
    fn add(self, b: Self) -> Self {
        match (self, b) {
            (Single(x), Single(y)) => Single(x + y),
            _ => Double(self.value() + b.value()),
        }
    }
}

#[derive(Clone, Copy)]
pub struct Field<'a> {
    lat: Column<'a>,
    lon: Column<'a>,
    height: Column<'a>,
}
pub struct Bands {
    pub gain: Vec<f64>,
    pub patina: Vec<f64>,
    pub vein: Vec<f64>,
}

pub struct Paint {
    pub colors: Vec<[u8; 4]>,
    pub opacity: Vec<f64>,
}

impl<'a> Field<'a> {
    pub fn new(lat: Column<'a>, lon: Column<'a>, height: Column<'a>) -> Option<Self> {
        (lat.len() == lon.len() && lat.len() == height.len()).then_some(Self { lat, lon, height })
    }

    fn sample(&self, i: usize) -> [Sample; 3] {
        let x = self.lon.at(i) * 111320.0;
        let y = self.lat.at(i) * 111320.0;
        let z = self.height.at(i);
        let fold = (x * 0.019 + y * 0.024 + z * 0.013).dsin();
        let vein = (z * 0.034 + y * 0.008 + x * (-0.011) + fold * 1.8).dsin();
        let patina = (y * 0.042 + x * (-0.037) + z * 0.017 + vein * 1.5).dsin();
        let gain = Single(1.0) + fold * 0.115 + vein * 0.085 + patina * 0.085;
        [gain, patina, vein]
    }

    pub fn bands(&self) -> Bands {
        let n = self.lat.len();
        let mut gain = Vec::with_capacity(n);
        let mut patina = Vec::with_capacity(n);
        let mut vein = Vec::with_capacity(n);
        for i in 0..n {
            let [g, p, v] = self.sample(i).map(Sample::value);
            gain.push(g);
            patina.push(p);
            vein.push(v);
        }
        Bands { gain, patina, vein }
    }

    /// Bake colour before chart splitting. Keep opacity fixed at both endpoints.
    pub fn paint(&self, tint: &[[f64; 3]], weight: &[f64]) -> Option<Paint> {
        let n = self.lat.len();
        if tint.len() != n || weight.len() != n {
            return None;
        }
        let mut colors = Vec::with_capacity(n);
        let mut opacity = Vec::with_capacity(n);
        for i in 0..n {
            let [gain, patina, vein] = self.sample(i);
            colors.push(color(tint[i], gain.value()));
            let w = weight[i];
            opacity.push(w + ((patina + vein * 0.6) * 0.49).value() * w * (1.0 - w));
        }
        Some(Paint { colors, opacity })
    }
}

fn color(tint: [f64; 3], gain: f64) -> [u8; 4] {
    let rgb = tint.map(|x| x * gain);
    if rgb.iter().any(|x| x.is_nan()) {
        return [0, 0, 0, 255];
    }
    // Scale all channels together to retain the rock's hue.
    let scale = 255.0 / rgb[0].max(rgb[1]).max(rgb[2]).max(255.0);
    let [r, g, b] = rgb.map(|v| (v * scale).round_ties_even() as u8);
    [r, g, b, 255]
}

#[cfg(test)]
mod tests {
    use super::*;
    use Column::{Double as D, Single as S};
    #[test]
    fn origin_and_endpoints() {
        let zero = D(&[0.; 2]);
        let field = Field::new(zero, zero, zero).unwrap();
        let p = field.paint(&[[20., 40., 60.]; 2], &[0., 1.]).unwrap();
        assert_eq!(p.colors, [[20, 40, 60, 255]; 2]);
        assert_eq!(p.opacity, [0., 1.]);
    }
    #[test]
    fn ties_and_hue() {
        assert_eq!(color([0.5, 1.5, 2.5], 1.), [0, 2, 2, 255]);
        assert_eq!(color([255., 127.5, 85.], 2.), [255, 128, 85, 255]);
    }
    #[test]
    fn source_precision() {
        let field = Field::new(S(&[0.6108307]), S(&[-99.93776]), S(&[1791.4236])).unwrap();
        assert_eq!(
            field.sample(0).map(|v| (v.value() as f32).to_bits()),
            [0x3f3cd916, 0xbf793de2, 0xbf7fe6d2]
        );
        let p = field.paint(&[[0.; 3]], &[0.5]).unwrap();
        let b = field.bands();
        let d = 0.49f32 * (b.patina[0] as f32 + 0.6f32 * b.vein[0] as f32);
        assert_eq!(p.opacity, [0.5 + f64::from(d) * 0.25]);
    }
    #[test]
    fn same_position_across_charts() {
        let f = Field::new(D(&[45.; 2]), D(&[-79.; 2]), S(&[234.5; 2])).unwrap();
        let b = f.bands();
        let p = f.paint(&[[215., 190., 123.]; 2], &[0.5; 2]).unwrap();
        assert_eq!(p.colors[0], p.colors[1]);
        assert_eq!(
            p.opacity[0],
            0.5 + 0.49 * (b.patina[0] + 0.6 * b.vein[0]) * 0.5 * 0.5
        );
        assert_eq!(p.opacity[0], p.opacity[1]);
    }
    #[test]
    fn inconsistent_inputs() {
        let a = D(&[0.]);
        assert!(Field::new(a, a, S(&[])).is_none());
        let f = Field::new(a, a, a).unwrap();
        assert!(f.paint(&[], &[1.]).is_none());
        assert!(f.paint(&[[0.; 3]], &[]).is_none());
    }
}
