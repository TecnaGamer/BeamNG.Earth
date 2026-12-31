//! What the weather and the elevation client have in common.
use std::sync::Arc;
use ureq::{config::ConfigBuilder, tls::TlsConfig, typestate::AgentScope, Agent};

pub(super) fn config() -> ConfigBuilder<AgentScope> {
    // Use the existing radio provider for this preview. No post-quantum
    // key exchange. Review provider and native object provenance before release.
    #[expect(deprecated, reason = "rustls 0.23.49 marks ring as classical TLS only")]
    let tls = TlsConfig::builder()
        .unversioned_rustls_crypto_provider(Arc::new(rustls::crypto::ring::default_provider()))
        .build();
    Agent::config_builder()
        .tls_config(tls)
        .proxy(None)
        .https_only(true)
        .max_redirects(0)
        .http_status_as_error(false)
        .max_response_header_size(16 * 1024)
        // Avoid retaining TLS buffers or stale sockets between refreshes.
        .max_idle_connections(0)
        .user_agent(format!(
            "BeamNG.Earth/{} (+https://github.com/TecnaGamer/BeamNG.Earth)",
            include_str!("../../../../VERSION").trim()
        ))
}
