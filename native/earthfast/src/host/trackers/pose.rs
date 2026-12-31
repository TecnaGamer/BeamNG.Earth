//! Tracker gates use fresh progress after each scheduling pass.
pub fn ready(progress: (usize, usize), traffic: bool) -> bool {
    let (done, want) = progress;
    done >= if traffic { want.div_ceil(2) } else { want }
}
pub fn visible(clearance: Option<f64>, limit: f64) -> bool {
    clearance.is_none_or(|eye| eye <= limit)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn odd_traffic_and_complete() {
        assert!(!ready((1, 3), true));
        assert!(ready((2, 3), true));
        assert!(!ready((2, 3), false));
        assert!(ready((0, 0), false));
        assert!(ready((usize::MAX, usize::MAX), true));
    }
    #[test]
    fn detail_boundary() {
        assert!(visible(None, 0.));
        assert!(visible(Some(3000.), 3000.));
        assert!(!visible(Some(3001.), 3000.));
    }
}
