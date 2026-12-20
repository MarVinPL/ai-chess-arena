//! reqwest 0.13 ships without a TLS provider (`rustls-no-provider`): every client is built
//! through here so the ring provider (used by reqwest 0.12 before) is installed first.
use std::sync::Once;

pub(crate) fn ensure_provider() {
    static INSTALL: Once = Once::new();
    INSTALL.call_once(|| {
        // Err means another provider is already installed; either is acceptable.
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
}

pub(crate) fn client_builder() -> reqwest::ClientBuilder {
    ensure_provider();
    let builder = reqwest::Client::builder();
    // rustls-platform-verifier needs an Android JNI/Java initialisation this app does not
    // perform, and then panics inside the first HTTPS request (the UI waits forever).
    // On Android trust the bundled Mozilla roots only; other platforms keep the OS verifier.
    #[cfg(target_os = "android")]
    let builder = builder.tls_certs_only(android_roots());
    builder
}

#[cfg(target_os = "android")]
fn android_roots() -> Vec<reqwest::Certificate> {
    webpki_root_certs::TLS_SERVER_ROOT_CERTS
        .iter()
        .filter_map(|der| reqwest::Certificate::from_der(der.as_ref()).ok())
        .collect()
}
