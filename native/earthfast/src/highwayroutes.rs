//! The host reads the registry once and supplies owned rows. Neither registry
//! compilation nor route lookup reads files or calls back into the host.
#[path = "../../world-server/src/highway_routes.rs"]
mod core;
use core::{Design, Network, Numbers, Registry, Relation, Route};
use pyo3::{
    exceptions::{PyKeyError, PyValueError},
    prelude::*,
};
use std::collections::HashMap;

type Pairs = HashMap<String, String>;
type Variant = (String, Option<String>, usize);
type Config = (
    String,
    Option<String>,
    Option<String>,
    Vec<(usize, String)>,
    HashMap<String, Variant>,
    Option<String>,
    Vec<(String, String)>,
    Option<(String, String)>,
);
type Source = (String, String, String, String, String);
type Panel = (String, String, Option<String>, Option<String>);

// Reject new pattern syntax until it has an exact native equivalent.
fn numbers(pattern: Option<&str>) -> PyResult<Numbers> {
    match pattern {
        None | Some(r"\d{1,4}[A-Z]?") => Ok(Numbers::Standard),
        Some("(?:[0-9]{1,3}[A-Z]?|H[123])") => Ok(Numbers::Interstate),
        Some("(?:[0-9]{1,4}[A-Z]?|A[0-9]A)") => Ok(Numbers::Florida),
        Some("[0-9]{1,4}(?:-[0-9]{1,2})?") => Ok(Numbers::Hyphenated),
        Some("[A-Z]{1,2}") => Ok(Numbers::Letters),
        Some(s) => Err(PyValueError::new_err(format!(
            "unsupported shield reference pattern {s}"
        ))),
    }
}

#[pyclass(frozen, module = "earthfast")]
struct HighwayRoutes(Registry);

#[pymethods]
impl HighwayRoutes {
    #[new]
    fn new(
        configs: HashMap<String, Config>,
        aliases: Pairs,
        prefixes: Pairs,
        context: HashMap<String, (String, String)>,
        modifiers: Vec<String>,
        modifier_aliases: Pairs,
    ) -> PyResult<Self> {
        let mut networks = HashMap::new();
        for (key, (kind, state, template, widths, variants, pattern, choices, display)) in configs {
            let display_hawaii = match display {
                None => false,
                Some((expr, replacement)) if expr == "^H([123])$" && replacement == r"H-\1" => true,
                _ => {
                    return Err(PyValueError::new_err(format!(
                        "unsupported display rule for {key}"
                    )))
                }
            };
            let mut redirects = Vec::new();
            for (p, n) in choices {
                redirects.push((numbers(Some(&p))?, n));
            }
            let designs = variants
                .into_iter()
                .map(|(k, (template, wide, min_chars))| {
                    (
                        k,
                        Design {
                            template,
                            wide,
                            min_chars,
                        },
                    )
                })
                .collect();
            networks.insert(
                key,
                Network {
                    kind,
                    state,
                    template,
                    widths,
                    designs,
                    numbers: numbers(pattern.as_deref())?,
                    redirects,
                    display_hawaii,
                },
            );
        }
        Ok(Self(Registry {
            networks,
            aliases,
            prefixes,
            context,
            modifiers: modifiers.into_iter().collect(),
            modifier_aliases,
        }))
    }
    fn network(&self, value: &str) -> String {
        self.0.network(value)
    }
    fn reference(&self, value: &str, net: &str) -> String {
        self.0.reference(value, net)
    }
    fn modifier(&self, value: &str) -> String {
        self.0.modifier(value)
    }
    fn recognize(
        &self,
        py: Python<'_>,
        way: String,
        destination: Option<String>,
        network: String,
        modifier: String,
        rows: Vec<Source>,
        state: String,
    ) -> Vec<Route> {
        py.detach(|| {
            let relations: Vec<_> = rows
                .into_iter()
                .map(|(kind, route, network, reference, modifier)| Relation {
                    kind,
                    route,
                    network,
                    reference,
                    modifier,
                })
                .collect();
            self.0.recognize(
                &way,
                destination.as_deref(),
                &network,
                &modifier,
                &relations,
                &state,
            )
        })
    }
    fn template(&self, network: &str, number: &str, modifier: &str) -> Option<String> {
        self.0
            .networks
            .get(network)?
            .template(number, modifier)
            .map(str::to_owned)
    }
    fn panel(&self, network: &str, number: &str, modifier: &str) -> PyResult<Panel> {
        let cfg = self
            .0
            .networks
            .get(network)
            .ok_or_else(|| PyKeyError::new_err(network.to_owned()))?;
        Ok((
            cfg.kind.clone(),
            cfg.state.clone().unwrap_or_default(),
            cfg.template(number, modifier).map(str::to_owned),
            cfg.display(number),
        ))
    }
    #[staticmethod]
    fn identity(network: &str, kind: &str, state: &str) -> String {
        core::identity_network(network, kind, state).into_owned()
    }
    // No change, explicit unknown network (only change kind and template),
    // or a recognized network (refresh the modifier and template).
    fn current(
        &self,
        network: &str,
        kind: &str,
        state: &str,
        number: &str,
        modifier: &str,
    ) -> Option<(Option<String>, String, Option<String>)> {
        let key = core::identity_network(network, kind, state);
        let Some((net, m)) = self.0.refresh(&key, modifier) else {
            return (!network.is_empty()).then(|| (None, "state".into(), None));
        };
        let template = self.template(&net, number, &m);
        Some((Some(net), m, template))
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("HIGHWAY_ROUTES_ABI", 1)?;
    m.add_class::<HighwayRoutes>()
}
