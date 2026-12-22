pub(super) const A: f64 = 6378137.;
pub(super) const F: f64 = 1. / 298.257223563;
pub(super) const B: f64 = A * (1. - F);
pub(super) const GM: f64 = 3.986004418e14;
pub(super) const OMEGA: f64 = 7.292115e-5;
pub(super) const E2: f64 = F * (2. - F);
pub(super) const M_RATIO: f64 = OMEGA * OMEGA * (A * A) * B / GM;
