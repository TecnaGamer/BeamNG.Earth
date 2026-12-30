//! Global turbine column contract. The sorted latitude column is searched
//! directly, so invalid order and NaNs must both reject the table.
pub(super) fn valid(lat: &[f64], lon: &[f64], ids: &[i64], kind: &[u8]) -> bool {
    let n = lat.len();
    n != 0
        && lon.len() == n
        && ids.len() == n
        && kind.len() == n
        && lat
            .iter()
            .zip(lon)
            .zip(ids)
            .zip(kind)
            .enumerate()
            .all(|(i, (((&la, &lo), &id), &k))| {
                la.abs() <= 85.0
                    && lo.abs() <= 180.0
                    && (i == 0 || la >= lat[i - 1])
                    && id > 0
                    && k <= 1
            })
}

#[cfg(test)]
mod tests {
    use super::valid;

    #[test]
    fn accepts_endpoints_and_repeated_latitudes() {
        assert!(valid(
            &[-85., 85., 85.],
            &[-180., 0., 180.],
            &[1, 2, 3],
            &[0, 1, 0]
        ));
    }

    #[test]
    fn rejects_empty_or_truncated_columns() {
        assert!(!valid(&[], &[], &[], &[]));
        assert!(!valid(&[1., 2.], &[3., 4.], &[1], &[0, 1]));
    }

    #[test]
    fn rejects_bad_positions_and_identities() {
        assert!(!valid(&[1., 0.], &[0., 0.], &[1, 2], &[0, 1]));
        assert!(!valid(&[f64::NAN], &[0.], &[1], &[0]));
        assert!(!valid(&[0.], &[f64::INFINITY], &[1], &[0]));
        assert!(!valid(&[86.], &[0.], &[1], &[0]));
        assert!(!valid(&[0.], &[-181.], &[1], &[0]));
        assert!(!valid(&[0.], &[0.], &[0], &[0]));
        assert!(!valid(&[0.], &[0.], &[1], &[2]));
    }
}
