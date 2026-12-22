//! Classify one place at a time. Brand vocabulary comes from the station
//! catalogue so display names and candidate selection cannot drift.
use std::collections::HashSet;

pub type Fuel = (bool, bool, bool);
pub struct Rules {
    pub gas: HashSet<String>,
    pub closed: HashSet<String>,
    pub fuel_ids: HashSet<String>,
    pub store_ids: HashSet<String>,
    pub fuel_names: HashSet<String>,
    pub store_names: HashSet<String>,
}

#[derive(Eq, PartialEq, Debug)]
pub enum Charger {
    Direct,
    CheckName,
    Other,
}

pub fn charging(category: &str, taxonomy: &str) -> bool {
    category.contains("charging") || taxonomy.contains("charging")
}

impl Rules {
    fn gas(&self, category: &str, taxonomy: &str) -> bool {
        self.gas.contains(category) || self.gas.contains(taxonomy)
    }

    pub fn charger(&self, category: &str, taxonomy: &str) -> Charger {
        if charging(category, taxonomy) {
            Charger::Direct
        } else if self.gas(category, taxonomy) {
            Charger::CheckName
        } else {
            Charger::Other
        }
    }

    pub fn fuel(
        &self,
        category: &str,
        taxonomy: &str,
        id: &str,
        status: &str,
        brand: &str,
    ) -> Option<Fuel> {
        if self.closed.contains(status) {
            return None;
        }
        let gas = self.gas(category, taxonomy);
        let (fuel, store) = if !id.is_empty() {
            (self.fuel_ids.contains(id), self.store_ids.contains(id))
        } else if brand.is_empty() {
            (false, false)
        } else {
            // Python strip() also treats ASCII information separators as spaces.
            let name = brand
                .trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
                .to_lowercase();
            (
                self.fuel_names.contains(&name),
                self.store_names.contains(&name),
            )
        };
        (gas || fuel || store).then_some((gas, fuel, store))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rules() -> Rules {
        let one = |s: &str| HashSet::from([s.to_owned()]);
        Rules {
            gas: one("gas_station"),
            closed: one("closed"),
            fuel_ids: one("Q1"),
            store_ids: one("Q2"),
            fuel_names: one("bp"),
            store_names: one("store"),
        }
    }

    #[test]
    fn closed_and_unknown_ids_override_names() {
        let r = rules();
        assert_eq!(r.fuel("gas_station", "", "Q1", "closed", ""), None);
        assert_eq!(r.fuel("shop", "", "unknown", "open", "BP"), None);
        assert_eq!(
            r.fuel("", "gas_station", "Q2", "open", "BP"),
            Some((true, false, true))
        );
    }

    #[test]
    fn whole_normalized_brand_only() {
        let r = rules();
        assert_eq!(
            r.fuel("", "", "", "", "\u{1c}BP\u{a0}"),
            Some((false, true, false))
        );
        assert_eq!(r.fuel("", "", "", "", "BP Pulse"), None);
        assert_eq!(
            r.fuel("", "", "", "", " Store "),
            Some((false, false, true))
        );
    }

    #[test]
    fn direct_charging_before_brand_check() {
        let r = rules();
        assert_eq!(
            r.charger("gas_station", "ev_charging_station"),
            Charger::Direct
        );
        assert_eq!(r.charger("ev_charging", ""), Charger::Direct);
        assert_eq!(r.charger("", "gas_station"), Charger::CheckName);
        assert_eq!(r.charger("Charging", ""), Charger::Other);
    }
}
