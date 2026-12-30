//! Decide eligibility and stable launch order from snapshots taken by the host.
pub fn install_error(installable: bool, consent: bool) -> Option<&'static str> {
    if !installable {
        Some("this program is not installed from here yet: see its page")
    } else if !consent {
        Some("the add-on's notice was not agreed to")
    } else {
        None
    }
}

pub fn launch_order(needs_prompt: &[bool]) -> Vec<usize> {
    let mut order = Vec::with_capacity(needs_prompt.len());
    for ask in [false, true] {
        order.extend((0..needs_prompt.len()).filter(|&i| needs_prompt[i] == ask));
    }
    order
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn notice_is_required_after_installability() {
        assert_eq!(install_error(false, false), install_error(false, true));
        assert_ne!(install_error(false, false), install_error(true, false));
        assert!(install_error(true, false).is_some());
        assert!(install_error(true, true).is_none());
    }

    #[test]
    fn prompt_last_and_stable() {
        assert!(launch_order(&[]).is_empty());
        assert_eq!(launch_order(&[true, false, true, false]), [1, 3, 0, 2]);
    }
}
