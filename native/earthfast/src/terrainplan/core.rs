//! Plan the dry and wet material variants in one traversal. The game names
//! cache files by source paths alone, so the first pack for a path tuple
//! supplies the description, slot size and colour space.
use std::collections::BTreeMap;
pub type Fields = BTreeMap<String, String>;
pub type Materials = BTreeMap<String, Fields>;
pub type Sources = [String; 4];
pub type Pack = (String, Sources, usize, bool, String);

pub fn base(path: &str, size: usize, default: usize) -> String {
    let Some(stem) = path.strip_suffix(".png") else {
        return path.to_owned();
    };
    let Some((prefix, tail)) = stem.rsplit_once("/bngEarth_base_") else {
        return path.to_owned();
    };
    let name = match tail.split_once('_') {
        Some((name, n)) if !n.is_empty() && n.bytes().all(|v| v.is_ascii_digit()) => name,
        _ => tail,
    };
    if name.is_empty() || !name.bytes().all(|v| v.is_ascii_alphabetic()) {
        return path.to_owned();
    }
    if size == default {
        format!("{prefix}/bngEarth_base_{name}.png")
    } else {
        format!("{prefix}/bngEarth_base_{name}_{size}.png")
    }
}

pub fn slot(
    f: &Fields,
    name: &str,
    size: usize,
    label: &str,
    default: Option<usize>,
    mut emit: impl FnMut(Pack),
) {
    let get = |field: &str| {
        let value = f
            .get(&format!("{field}{name}Tex"))
            .filter(|v| !v.is_empty())?;
        Some(match default {
            Some(d) => base(value, size, d),
            None => value.clone(),
        })
    };
    if let (Some(b), Some(ao)) = (get("baseColor"), get("ao")) {
        emit((
            "color".into(),
            [b.clone(), b.clone(), b, ao],
            size,
            name == "Base",
            format!("{label} {} colour", name.to_lowercase()),
        ));
    }
    if let (Some(r), Some(h), Some(n)) = (get("roughness"), get("height"), get("normal")) {
        emit((
            "pack".into(),
            [r, h, n.clone(), n],
            size,
            false,
            format!("{label} {} pack", name.to_lowercase()),
        ));
    }
}

#[derive(Default)]
pub struct Plan {
    pub packs: Vec<Pack>,
    pub wet: Vec<(String, Vec<usize>)>,
    by_path: BTreeMap<Sources, usize>,
    by_name: BTreeMap<String, usize>,
}

impl Plan {
    fn add(&mut self, pack: Pack) -> usize {
        *self.by_path.entry(pack.1.clone()).or_insert_with(|| {
            self.packs.push(pack);
            self.packs.len() - 1
        })
    }

    fn wet_layer(&mut self, name: &str) -> usize {
        *self.by_name.entry(name.to_owned()).or_insert_with(|| {
            self.wet.push((name.into(), Vec::new()));
            self.wet.len() - 1
        })
    }
}

pub struct Input {
    pub level: Materials,
    pub stock: Materials,
    pub fallback: Materials,
    pub runtime: Materials,
    pub layers: Vec<String>,
    pub steps: BTreeMap<usize, Fields>,
    pub sizes: Vec<usize>,
    pub detail: usize,
    pub macro_px: usize,
    pub default: usize,
    pub root: String,
}

impl Input {
    pub fn plan(&self, active: Option<usize>, wet_only: bool) -> Plan {
        let mut out = Plan::default();
        let slots = [("Detail", self.detail), ("Macro", self.macro_px)];
        if !wet_only {
            let mut emit = |p| {
                out.add(p);
            };
            for (name, f) in &self.level {
                for (kind, size) in slots {
                    slot(f, kind, size, name, None, &mut emit);
                    if let Some(s) = self.stock.get(name) {
                        slot(
                            s,
                            kind,
                            size,
                            &format!("{name} stock colour"),
                            None,
                            &mut emit,
                        );
                    }
                }
                for &n in &self.sizes {
                    slot(
                        f,
                        "Base",
                        n,
                        &format!("{name} {n}"),
                        Some(self.default),
                        &mut emit,
                    );
                }
            }
            for (table, kind) in [(&self.fallback, "fallback"), (&self.runtime, "runtime")] {
                for (name, f) in table {
                    if kind == "runtime" && self.level.contains_key(name) {
                        continue;
                    }
                    for (slot_name, n) in slots {
                        slot(f, slot_name, n, &format!("{name} {kind}"), None, &mut emit);
                    }
                }
            }
        }
        if self.steps.is_empty() || self.layers.is_empty() {
            return out;
        }
        for (name, fields) in self.level.iter().chain(&self.fallback).chain(&self.runtime) {
            if !self.layers.iter().any(|p| match p.strip_prefix('^') {
                Some(prefix) => name.starts_with(prefix),
                None => name.contains(p),
            }) {
                continue;
            }
            let layer = out.wet_layer(name);
            let mut f = self.level.get(name).cloned().unwrap_or_default();
            f.extend(fields.clone());
            for (step, changes) in &self.steps {
                let mut g = f.clone();
                g.extend(
                    changes
                        .iter()
                        .map(|(k, v)| (k.clone(), format!("{}{v}", self.root))),
                );
                let mut emit = |pack, tracked| {
                    let i = out.add(pack);
                    if tracked {
                        out.wet[layer].1.push(i);
                    }
                };
                slot(
                    &g,
                    "Macro",
                    self.macro_px,
                    &format!("{name} wet {step}"),
                    None,
                    |p| emit(p, true),
                );
                for &n in &self.sizes {
                    if !wet_only || Some(n) == active {
                        slot(
                            &g,
                            "Base",
                            n,
                            &format!("{name} wet {step} {n}"),
                            Some(self.default),
                            |p| emit(p, Some(n) == active),
                        );
                    }
                }
            }
        }
        out
    }
}

/// The active wet layers gate changes in the game. Other photo sizes
/// are needed only after a settings change.
pub fn order(rows: Vec<(String, String, usize, bool)>, active: Option<usize>) -> Vec<String> {
    let mut ranked: Vec<_> = rows
        .into_iter()
        .map(|(key, description, size, wet)| {
            let priority = if wet {
                0
            } else if active.is_some_and(|n| n != 0 && size != n)
                && description.split(' ').any(|s| s == "base")
            {
                2
            } else {
                1
            };
            (priority, key)
        })
        .collect();
    ranked.sort_unstable();
    ranked.into_iter().map(|(_, key)| key).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn photo_suffix() {
        let p = "/level/bngEarth_base_ao_4096.png";
        assert_eq!(base(p, 2048, 2048), "/level/bngEarth_base_ao.png");
        assert_eq!(base(p, 512, 2048), "/level/bngEarth_base_ao_512.png");
        assert_eq!(base("a.png", 512, 2048), "a.png");
    }
    #[test]
    fn first_pack_wins_and_wet_layers_share_it() {
        let f = Fields::from([
            ("baseColorMacroTex".into(), "a".into()),
            ("aoMacroTex".into(), "b".into()),
        ]);
        let data = Input {
            level: Materials::from([("A".into(), f.clone()), ("B".into(), f)]),
            stock: Materials::new(),
            fallback: Materials::new(),
            runtime: Materials::new(),
            layers: vec!["^".into()],
            steps: BTreeMap::from([(1, Fields::new())]),
            sizes: vec![1024],
            detail: 1024,
            macro_px: 512,
            default: 2048,
            root: String::new(),
        };
        let plan = data.plan(Some(1024), false);
        assert_eq!(plan.packs.len(), 1);
        assert_eq!(plan.packs[0].4, "A macro colour");
        assert_eq!(plan.wet, [("A".into(), vec![0]), ("B".into(), vec![0])]);
    }
}
