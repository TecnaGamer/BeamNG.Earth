use super::*;

fn point() -> Vec<u8> {
    let mut raw = vec![1, 1, 0, 0, 0];
    raw.extend(1.25f64.to_le_bytes());
    raw.extend((-2.5f64).to_le_bytes());
    raw
}

#[test]
fn mixed_endian_collection_keeps_highest_kind() {
    let mut raw = vec![0, 0, 0, 0, 7, 0, 0, 0, 2];
    raw.extend(point());
    raw.extend([1, 2, 0, 0, 0, 1, 0, 0, 0]);
    raw.extend(&point()[5..]);
    assert_eq!(parse(&raw), Ok((2, vec![vec![vec![[1.25, -2.5]]]])));
}

#[test]
fn counts_are_checked_before_allocation() {
    assert_eq!(
        parse(&[1, 2, 0, 0, 0, 0xff, 0xff, 0xff, 0xff]),
        Err(WkbError::Truncated)
    );
    assert_eq!(parse(&[1, 3, 0, 0, 0, 1, 0, 0, 0]), Err(WkbError::Count(9)));
    assert_eq!(parse(&[1, 1, 0, 0, 0x20]), Err(WkbError::Truncated));
    assert_eq!(parse(&[1, 9, 0, 0, 0]), Err(WkbError::Unsupported(9)));
}

#[test]
fn deep_multi_is_iterative() {
    let mut raw = [1, 4, 0, 0, 0, 1, 0, 0, 0].repeat(4096);
    raw.extend(point());
    assert_eq!(parse(&raw), parse(&point()));
}

#[test]
fn clipping_interpolates_height_and_removes_duplicates() {
    let input = [
        -1., 0., 1., 1., 0., 3., 1., 1., 4., 1., 1., 4., -1., 1., 2., -1., 0., 1.,
    ];
    let (got, crossed) = clip(&input, 3, [0., 0., 1., 1.]).unwrap().unwrap();
    assert!(crossed);
    assert_eq!(
        got,
        [0., 0., 2., 1., 0., 3., 1., 1., 4., 0., 1., 3., 0., 0., 2.]
    );
}

#[test]
fn clipping_promotes_only_at_a_crossing() {
    let ring = [-1., 0., 1., 0., 1., 1., -1., 1.];
    assert!(matches!(
        clip32(&ring, 2, [-1., -1., 2., 2.], [true; 4]),
        Ok(Some(Precision::Single(_)))
    ));
    assert!(matches!(
        clip32(&ring, 2, [0., -1., 2., 2.], [true; 4]),
        Ok(Some(Precision::Double(_)))
    ));
}

#[test]
fn exact_zero_and_near_zero_have_distinct_results() {
    let s = [
        -76.59081364689875,
        39.28827667649361,
        -76.59105676668149,
        39.28848042399229,
        -76.59104451610447,
        39.28847175070115,
        -76.59104451610447,
        39.28847175070115,
        -76.59105676668149,
        39.28848042399229,
        -76.59081364689875,
        39.28827667649361,
    ];
    assert!(zero_area(&s, 2).unwrap());
    let thin = [0., 0., 1., 0., 1., 1e-300];
    assert!(!zero_area(&thin, 2).unwrap());
}

#[test]
fn rdp_keeps_first_maximum_and_never_collapses_a_ring() {
    let ring = [0., 0., 0.5, 0., 1., 0., 1., 1., 0., 1., 0., 0.];
    assert_eq!(
        simplify(&ring, 2, 0.).unwrap(),
        [0., 0., 1., 0., 1., 1., 0., 1., 0., 0.]
    );
    assert_eq!(simplify(&ring, 2, 20.), None);
    assert_eq!(simplify(&[0., 0., 1., 1., 1., 0., 0., 0.], 2, 0.1), None);
}
