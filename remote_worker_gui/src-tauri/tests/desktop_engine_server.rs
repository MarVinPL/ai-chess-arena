//! Runs the unit tests of the desktop engine adapter on Windows CI (Issue #868).
//! The library test binary links the whole Tauri runtime, which needs an
//! application manifest to start on Windows; these modules do not use Tauri.
#[path = "../src/tls.rs"]
mod tls;
#[allow(dead_code)]
#[path = "../src/android_local_llama.rs"]
mod android_local_llama;
#[allow(dead_code)]
#[path = "../src/desktop_engine_server.rs"]
mod desktop_engine_server;
