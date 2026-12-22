//! Cut road rings at mapped fractions of their unprojected lengths.
//! Keep NumPy's pairwise mean, sequential prefix sums and interpolation
//! arithmetic so adjoining sections meet at identical lon/lat positions.
use super::ranges::np_sum;
use std::borrow::Cow;

type Point = [f64; 2];

fn arc(ring: &[Point]) -> Vec<f64> {
    let mut s: Vec<_> = ring.iter().map(|p| p[1]).collect();
    let c = libm::cos((np_sum(&s) / s.len() as f64).to_radians());
    // Reuse the latitude scratch for cumulative distances. Fractions
    // use these prefix sums, not the pairwise total used for length in m.
    s[0] = 0.;
    for (i, pair) in ring.windows(2).enumerate() {
        let [x, y] = pair[0];
        let [u, v] = pair[1];
        s[i + 1] = s[i] + libm::hypot((u - x) * c, v - y);
    }
    s
}

/// 'upper' is the first station strictly past x. An exact hit takes
/// the last of any equal stations, even for signed-zero coordinates.
pub(in crate::terrain::roads) fn endpoint(ring: &[Point], s: &[f64], x: f64, upper: usize) -> Point {
    if x.is_nan() {
        return [x; 2];
    }
    if upper == 0 {
        return ring[0];
    }
    let i = upper - 1;
    if upper == ring.len() || s[i] == x {
        return ring[i];
    }
    std::array::from_fn(|j| {
        let a = ring[i][j];
        let b = ring[upper][j];
        // Divide before multiplying to match np.interp.
        let slope = (b - a) / (s[upper] - s[i]);
        let value = (x - s[i]) * slope + a;
        if !value.is_nan() {
            return value;
        }
        let other = (x - s[upper]) * slope + b;
        if other.is_nan() && a == b {
            a
        } else {
            other
        }
    })
}

fn cut<'a>(ring: &'a [Point], s: &[f64], from: f64, to: f64) -> Cow<'a, [Point]> {
    let first = s.partition_point(|&v| v <= from);
    let end = s.partition_point(|&v| v < to);
    let past = end + s[end..].partition_point(|&v| v <= to);
    // A cut exactly at vertices can borrow the contiguous portion if the
    // final station is unique. Repeated final stations must not leak in.
    if first > 0 && first <= end && past == end + 1 && s[first - 1] == from {
        return Cow::Borrowed(&ring[first - 1..=end]);
    }
    let mut out = Vec::with_capacity(2 + end.saturating_sub(first));
    out.push(endpoint(ring, s, from, first));
    if first < end {
        out.extend_from_slice(&ring[first..end]);
    }
    out.push(endpoint(ring, s, to, past));
    Cow::Owned(out)
}

/// Retain original piece indices for feature keys, in input order.
/// An exact whole range returns the ring even when its length is zero.
/// Other ranges of a degenerate ring yield fewer than two points and
/// are omitted, as in roads._parts_by_level_new.
pub fn split_indexed<'a>(
    ring: &'a [[f64; 2]],
    pieces: &[(f64, f64)],
) -> Vec<(usize, Cow<'a, [[f64; 2]]>)> {
    if ring.len() < 2 || pieces.is_empty() {
        return Vec::new();
    }
    let mut out = Vec::with_capacity(pieces.len());
    let mut stations = None;
    for (i, &(a, b)) in pieces.iter().enumerate() {
        if a == 0. && b == 1. {
            out.push((i, Cow::Borrowed(ring)));
            continue;
        }
        let s = stations.get_or_insert_with(|| arc(ring));
        let total = s[ring.len() - 1];
        if total > 0. {
            out.push((i, cut(ring, s, a * total, b * total)));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sloping_segments_match_development_endpoint_bits() {
        let ring = [
            [6.98, 61.14],
            [6.91, 61.03],
            [6.98, 61.01],
            [7.02, 61.11],
            [7.08, 60.95],
            [7.05, 60.94],
            [7.04, 60.85],
            [7.01, 60.80],
            [7.03, 60.74],
        ];
        let result = split_indexed(&ring, &[(0.14, 0.85)]);
        let part = &result[0].1;
        assert_eq!(&part[1..part.len() - 1], &ring[1..7]);
        assert_eq!(
            part[0].map(f64::to_bits),
            [0x401bb3c27188d9ce, 0x404e86f790d0d303]
        );
        assert_eq!(
            part[7].map(f64::to_bits),
            [0x401c1efd9d5bf584, 0x404e6ab91a62176a]
        );
    }

    #[test]
    fn whole_shortcut_preserves_duplicates_and_piece_keys() {
        let ring = [[1., 2.]; 3];
        let pieces = [(0., 0.5), (-0., 1.), (0., 1. - f64::EPSILON), (0., 1.)];
        let result = split_indexed(&ring, &pieces);
        assert_eq!(result.len(), 2);
        for ((i, part), expected) in result.iter().zip([1, 3]) {
            assert_eq!(*i, expected);
            assert!(matches!(part, Cow::Borrowed(_)));
            assert!(std::ptr::eq(part.as_ref(), &ring[..]));
        }
        assert!(split_indexed(&ring[..1], &pieces).is_empty());
        assert!(split_indexed(&[], &pieces).is_empty());
        assert!(split_indexed(&ring, &[]).is_empty());
    }

    #[test]
    fn exact_stations_exclude_duplicate_endpoints_and_preserve_their_bits() {
        let ring = [[0., 0.], [0., 1.], [-0., 1.], [0., 2.], [0., 4.]];
        let result = split_indexed(&ring, &[(0., 0.25), (0.25, 0.5), (0.125, 0.75)]);
        assert_eq!(result[0].1.len(), 2);
        assert_eq!(result[1].1.len(), 2);
        assert_eq!(result[0].1[1][0].to_bits(), (-0_f64).to_bits());
        assert_eq!(result[1].1[0][0].to_bits(), (-0_f64).to_bits());
        assert!(matches!(result[1].1, Cow::Borrowed(_)));
        assert_eq!(
            result[2].1.as_ref(),
            &[[0., 0.5], [0., 1.], [-0., 1.], [0., 2.], [0., 3.]]
        );
    }

    #[test]
    fn almost_whole_is_still_cut_and_outside_ends_are_clamped() {
        let ring = [[0., 0.], [0., 0.], [0., 1.], [0., 1.]];
        let b = 1. - f64::EPSILON;
        let result = split_indexed(&ring, &[(0., b), (-1., 2.), (0.75, 0.25)]);
        assert_eq!(result[0].1.as_ref(), &[[0., 0.], [0., b]]);
        assert_eq!(result[1].1.len(), 6);
        assert_eq!(result[2].1.as_ref(), &[[0., 0.75], [0., 0.25]]);
    }
}
