//! Highway identities and shield choices. The caller supplies the network
//! registry once. There is no file access in the recognition path.
use std::collections::{BTreeSet, HashMap, HashSet};

#[derive(Debug, Default)]
pub struct Registry {
    pub networks: HashMap<String, Network>,
    pub aliases: HashMap<String, String>,
    pub prefixes: HashMap<String, String>,
    pub context: HashMap<String, (String, String)>,
    pub modifiers: HashSet<String>,
    pub modifier_aliases: HashMap<String, String>,
}

#[derive(Debug, Default)]
pub struct Network {
    pub kind: String,
    pub state: Option<String>,
    pub template: Option<String>,
    pub widths: Vec<(usize, String)>,
    pub designs: HashMap<String, Design>,
    pub numbers: Numbers,
    pub redirects: Vec<(Numbers, String)>,
    pub display_hawaii: bool,
}

#[derive(Debug)]
pub struct Design {
    pub template: String,
    pub wide: Option<String>,
    pub min_chars: usize,
}

#[derive(Debug, Default, Clone, Copy)]
pub enum Numbers {
    #[default]
    Standard,
    Interstate,
    Florida,
    Hyphenated,
    Letters,
}

pub type Route = (String, String, String);

pub struct Relation {
    pub kind: String,
    pub route: String,
    pub network: String,
    pub reference: String,
    pub modifier: String,
}

fn space(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

// Unicode 15.0 decimal blocks used by the reference runtime's default
// pattern. The explicit [0-9] rules in networks.json are ASCII-only.
fn decimal(c: char) -> bool {
    if c.is_ascii() {
        return c.is_ascii_digit();
    }
    const ZERO: &[u32] = &[
        0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66, 0xde6,
        0xe50, 0xed0, 0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90,
        0x1b50, 0x1bb0, 0x1c40, 0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0,
        0xff10, 0x104a0, 0x10d30, 0x11066, 0x110f0, 0x11136, 0x111d0, 0x112f0, 0x11450, 0x114d0,
        0x11650, 0x116c0, 0x11730, 0x118e0, 0x11950, 0x11c50, 0x11d50, 0x11da0, 0x11f50, 0x16a60,
        0x16ac0, 0x16b50, 0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0,
        0x1e950, 0x1fbf0,
    ];
    let n = c as u32;
    let i = ZERO.partition_point(|&z| z <= n);
    i != 0 && n - ZERO[i - 1] < 10
}

fn numbered(s: &str, max: usize, digit: fn(char) -> bool) -> bool {
    let digits = s
        .strip_suffix(|c: char| c.is_ascii_uppercase())
        .unwrap_or(s);
    !digits.is_empty() && digits.chars().take(max + 1).count() <= max && digits.chars().all(digit)
}
fn hawaii(s: &str) -> bool {
    matches!(s, "H1" | "H2" | "H3")
}
impl Numbers {
    pub fn matches(self, s: &str) -> bool {
        let ascii =
            |s: &str, n| (1..=n).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_digit());
        match self {
            Self::Standard => numbered(s, 4, decimal),
            Self::Interstate => hawaii(s) || numbered(s, 3, |c| c.is_ascii_digit()),
            Self::Florida => {
                numbered(s, 4, |c| c.is_ascii_digit())
                    || matches!(s.as_bytes(), [b'A', b'0'..=b'9', b'A'])
            }
            Self::Hyphenated => s
                .split_once('-')
                .map_or_else(|| ascii(s, 4), |(a, b)| ascii(a, 4) && ascii(b, 2)),
            Self::Letters => {
                (1..=2).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_uppercase())
            }
        }
    }
}

fn number_token(s: &str) -> bool {
    !s.is_empty()
        && s.bytes()
            .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == b'-')
}

// A space can separate the prefix and the number or start a modifier.
// Try the separated spelling first so e.g. "MO AA" is not a bare number.
fn split_modifier(s: &str) -> Option<(&str, &str)> {
    let Some((n, m)) = s.split_once(space) else {
        return Some((s, ""));
    };
    let m = m.trim_start_matches(space);
    (!m.is_empty() && m.bytes().all(|c| c.is_ascii_uppercase() || c == b' ')).then_some((n, m))
}
fn prefixed(s: &str) -> Option<(&str, &str, &str)> {
    let rest = s.trim_start_matches(|c: char| c.is_ascii_uppercase() || c == ':');
    let prefix = &s[..s.len() - rest.len()];
    if prefix.is_empty() {
        return None;
    }
    let value = rest.trim_start_matches([' ', '.', '-']);
    if value.len() != rest.len() {
        if let Some((n, m)) = split_modifier(value) {
            if number_token(n) {
                return Some((prefix, n, m));
            }
        }
        // The greedy separator may have consumed a final hyphen which
        // is itself a legal number token.
        let sep = &rest[..rest.len() - value.len()];
        if sep.len() > 1 && sep.ends_with('-') {
            if let Some((n, m)) = split_modifier(&rest[sep.len() - 1..]) {
                if number_token(n) {
                    return Some((prefix, n, m));
                }
            }
        }
    }
    let (n, m) = split_modifier(rest)?;
    Numbers::Standard.matches(n).then_some((prefix, n, m))
}

impl Registry {
    fn alias<'a>(&'a self, raw: &'a str) -> &'a str {
        self.aliases.get(raw).map_or(raw, String::as_str)
    }
    pub fn network(&self, value: &str) -> String {
        let upper = value.trim_matches(space).to_uppercase();
        let mut key = self.alias(&upper);
        if self.networks.contains_key(key) {
            return key.to_owned();
        }
        while let Some((base, part)) = key.rsplit_once(':') {
            if !base.contains(':') || !self.modifiers.contains(part) {
                break;
            }
            if self.networks.contains_key(base) {
                return base.to_owned();
            }
            key = base;
        }
        String::new()
    }
    pub fn reference(&self, value: &str, net: &str) -> String {
        let mut raw = value.trim_matches(space).to_uppercase();
        if net == "US:I" && matches!(raw.as_str(), "H-1" | "H-2" | "H-3") {
            raw.remove(1);
        }
        let rule = self
            .networks
            .get(net)
            .map(|n| n.numbers)
            .unwrap_or_default();
        if rule.matches(&raw) {
            raw
        } else {
            String::new()
        }
    }
    pub fn modifier(&self, value: &str) -> String {
        let upper = value.to_uppercase();
        upper
            .split(space)
            .filter(|s| !s.is_empty())
            .map(|word| self.modifier_aliases.get(word).map_or(word, String::as_str))
            .collect::<Vec<_>>()
            .join(" ")
    }
    fn adjusted_modifier(&self, raw: &str, net: &str, explicit: &str, fallback: &str) -> String {
        if !explicit.is_empty() {
            return self.modifier(explicit);
        }
        let suffix: String = raw.chars().skip(net.chars().count()).collect();
        let suffix = suffix.trim_matches(':').replace(':', " ");
        self.modifier(if suffix.is_empty() { fallback } else { &suffix })
    }
    fn prefix(&self, p: &str, state: &str) -> String {
        match p {
            "SR" | "SH" if !state.is_empty() => self.network(&format!("US:{state}")),
            "WYO" => self.network("US:WY"),
            _ => {
                if let Some((region, net)) = self.context.get(p) {
                    if region == state {
                        self.network(net)
                    } else {
                        String::new()
                    }
                } else {
                    self.network(self.prefixes.get(p).map_or(p, String::as_str))
                }
            }
        }
    }

    fn way(&self, raw: &str, network: &str, modifier: &str, state: &str) -> Option<Route> {
        let upper = raw.trim_matches(space).to_uppercase();
        let raw = upper.as_str();
        let (mut net, number, suffix) = if let Some((prefix, n, m)) = prefixed(raw) {
            (self.prefix(prefix, state), n, m)
        } else {
            let net = self.network(network);
            if net.is_empty() {
                return None;
            }
            if !self.reference(raw, &net).is_empty() {
                (net, raw, "")
            } else {
                let (n, m) = split_modifier(raw)?;
                if m.is_empty() || !number_token(n) {
                    return None;
                }
                (net, n, m)
            }
        };
        let config = self.networks.get(&net)?;
        for (rule, target) in &config.redirects {
            if rule.matches(number) {
                net = target.clone();
                break;
            }
        }
        let number = self.reference(number, &net);
        if number.is_empty() {
            return None;
        }
        let modifier = self.modifier(if suffix.is_empty() { modifier } else { suffix });
        if modifier
            .split_whitespace()
            .any(|w| !self.modifiers.contains(w))
        {
            return None;
        }
        Some((net, number, modifier))
    }

    fn relation(&self, r: &Relation, state: &str) -> Option<Route> {
        if r.kind != "route" || r.route != "road" {
            return None;
        }
        let net = self.network(&r.network);
        let config = self.networks.get(&net)?;
        let mut number = self.reference(&r.reference, &net);
        let mut fallback = String::new();
        if number.is_empty() {
            let region = config.state.as_deref().unwrap_or(state);
            let (_, n, m) = r
                .reference
                .split([';', '|', '/'])
                .filter_map(|s| self.way(s, &net, "", region))
                .filter(|(key, _, _)| {
                    key == &net
                        || net
                            .strip_prefix(key)
                            .is_some_and(|tail| tail.starts_with(':'))
                })
                .min()?;
            number = n;
            fallback = m;
        }
        let raw = r.network.to_uppercase();
        let modifier = self.adjusted_modifier(self.alias(&raw), &net, &r.modifier, &fallback);
        Some((net, number, modifier))
    }

    /// Only relations suppress way numbers. Several way numbers on the
    /// same network still belong on the sign. Destination boards ignore relations.
    pub fn recognize(
        &self,
        way: &str,
        destination: Option<&str>,
        network: &str,
        modifier: &str,
        relations: &[Relation],
        state: &str,
    ) -> Vec<Route> {
        let mut found = BTreeSet::new();
        if destination.is_none() {
            found.extend(relations.iter().filter_map(|r| self.relation(r, state)));
        }
        let preferred: HashSet<_> = found.iter().map(|r| r.0.clone()).collect();
        for raw in destination.unwrap_or(way).split([';', '|', '/']) {
            if let Some(route) = self.way(raw, network, modifier, state) {
                if !preferred.contains(&route.0) {
                    found.insert(route);
                }
            }
        }
        found.into_iter().collect()
    }

    pub fn refresh(&self, network: &str, modifier: &str) -> Option<(String, String)> {
        let raw = network.to_uppercase();
        let raw = self.alias(&raw);
        let net = self.network(raw);
        if net.is_empty() {
            return None;
        }
        let m = self.adjusted_modifier(raw, &net, modifier, "");
        Some((net, m))
    }
}

pub fn identity_network<'a>(
    network: &'a str,
    kind: &str,
    state: &str,
) -> std::borrow::Cow<'a, str> {
    if !network.is_empty() {
        return network.into();
    }
    match kind {
        "interstate" => "US:I".into(),
        "us" => "US:US".into(),
        _ => format!("US:{state}").into(),
    }
}

impl Network {
    pub fn template(&self, reference: &str, modifier: &str) -> Option<&str> {
        let length = reference.chars().count();
        if let Some(d) = self.designs.get(modifier) {
            if length >= d.min_chars {
                if let Some(wide) = &d.wide {
                    return Some(wide);
                }
            }
            return Some(&d.template);
        }
        self.widths
            .iter()
            .rev()
            .find(|(min, _)| length >= *min)
            .map(|(_, name)| name.as_str())
            .or(self.template.as_deref())
    }
    pub fn display(&self, reference: &str) -> Option<String> {
        if !self.display_hawaii {
            return None;
        }
        let s = reference.strip_suffix('\n').unwrap_or(reference);
        Some(if hawaii(s) {
            reference.replacen('H', "H-", 1)
        } else {
            reference.to_owned()
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn registry() -> Registry {
        let mut r = Registry::default();
        for net in ["US:I", "US:US", "US:KS", "US:TX", "US:TX:FM"] {
            r.networks.insert(net.into(), Network::default());
        }
        r.networks.get_mut("US:I").unwrap().numbers = Numbers::Interstate;
        r.aliases.insert("US:TX:FARM".into(), "US:TX:FM".into());
        r.context.insert("K".into(), ("KS".into(), "US:KS".into()));
        r.modifier_aliases.insert("BUS".into(), "BUSINESS".into());
        r.modifiers.extend(["BUSINESS".into(), "LOOP".into()]);
        r.prefixes.insert("I".into(), "US:I".into());
        r.prefixes.insert("US".into(), "US:US".into());
        r
    }
    #[test]
    fn number_alphabets() {
        assert!(Numbers::Standard.matches("２3B"));
        assert!(!Numbers::Standard.matches("²"));
        assert!(Numbers::Florida.matches("A1A"));
        assert!(Numbers::Letters.matches("AA"));
        assert!(Numbers::Hyphenated.matches("112-13"));
        assert!(!Numbers::Hyphenated.matches("112-133"));
        assert_eq!(registry().reference(" h-1 ", "US:I"), "H1");
        assert!(!Numbers::Interstate.matches("1234"));
    }
    #[test]
    fn way_and_relation_precedence() {
        let r = registry();
        let rel = Relation {
            kind: "route".into(),
            route: "road".into(),
            network: "US:I:BUSINESS:LOOP".into(),
            reference: "I 80;I 20".into(),
            modifier: String::new(),
        };
        let rows = r.recognize("US 7|I9/US 10;US 7", None, "", "", &[rel], "");
        assert_eq!(
            rows,
            vec![
                ("US:I".into(), "20".into(), "BUSINESS LOOP".into()),
                ("US:US".into(), "10".into(), "".into()),
                ("US:US".into(), "7".into(), "".into())
            ]
        );
    }
    #[test]
    fn contextual_prefixes_and_bare_numbers() {
        let r = registry();
        assert_eq!(
            r.recognize("K5;SH 1 bus;7", None, "", "", &[], "KS").len(),
            2
        );
        assert!(r
            .recognize("K5;SH 1 bus;7", None, "", "", &[], "")
            .is_empty());
        assert_eq!(
            r.recognize("7", Some("K5"), "US:I", "", &[], "KS")[0].0,
            "US:KS"
        );
        assert_eq!(r.network("us:tx:farm"), "US:TX:FM");
        assert_eq!(r.network("US:I:BAD:LOOP"), "");
    }
    #[test]
    fn shield_variants() {
        let mut n = Network {
            display_hawaii: true,
            template: Some("base".into()),
            widths: vec![(3, "long".into())],
            ..Default::default()
        };
        n.designs.insert(
            "LOOP".into(),
            Design {
                template: "loop".into(),
                wide: Some("wide".into()),
                min_chars: 3,
            },
        );
        assert_eq!(n.template("2", ""), Some("base"));
        assert_eq!(n.template("300", ""), Some("long"));
        assert_eq!(n.template("300", "LOOP"), Some("wide"));
        assert_eq!(n.display("H3").as_deref(), Some("H-3"));
        assert_eq!(n.display("H4").as_deref(), Some("H4"));
    }
    #[test]
    fn stale_identity() {
        assert_eq!(identity_network("", "us", "TX"), "US:US");
        assert_eq!(identity_network("", "state", "KS"), "US:KS");
        assert_eq!(identity_network("old", "us", ""), "old");
        assert_eq!(
            registry().refresh("US:I:BUSINESS:LOOP", ""),
            Some(("US:I".into(), "BUSINESS LOOP".into()))
        );
        assert_eq!(
            registry().refresh("US:I:BUSINESS:LOOP", "bus"),
            Some(("US:I".into(), "BUSINESS".into()))
        );
    }
}
