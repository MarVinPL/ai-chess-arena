//! Embedded llama.cpp library availability attestation on Android.
//!
//! This is a **read-only, fail-closed preflight**, not an inference engine.
//! Only Android's own ApplicationInfo.nativeLibraryDir is examined. A remote
//! job, JavaScript, downloaded GGUF, or environment variable cannot choose
//! the dynamic library. A localhost llama-server alias is not native evidence.
//!
//! Until a pinned upstream llama.cpp build is packaged and its ABI reviewed,
//! this will correctly report unavailable. NEVER activate production dispatch
//! based on this diagnostic alone.
#[cfg(target_os = "android")]
use jni::{objects::{JObject, JString}, JavaVM};
#[cfg(target_os = "android")]
use crate::native_bridge_loader::{open_library, LoadErrors};
#[cfg(target_os = "android")]
use std::ffi::CStr;
#[cfg(target_os = "android")]
use std::path::{Path, PathBuf};

#[cfg(target_os = "android")]
pub(crate) fn native_library_dir() -> Result<PathBuf, String> {
    let context = ndk_context::android_context();
    let vm = unsafe { JavaVM::from_raw(context.vm().cast()) }
        .map_err(|_| "Brak środowiska Android JNI")?;
    let mut env = vm.attach_current_thread()
        .map_err(|_| "Nie można odczytać bibliotek aplikacji")?;
    let context = unsafe { JObject::from_raw(context.context().cast()) };
    let app_info = env.call_method(
        &context, "getApplicationInfo",
        "()Landroid/content/pm/ApplicationInfo;", &[],
    ).map_err(|_| "Brak danych pakietu Android")?.l()
        .map_err(|_| "Brak danych pakietu Android")?;
    if app_info.is_null() {
        return Err("Nieznany pakiet Android".into());
    }
    let dir = env.get_field(
        &app_info, "nativeLibraryDir", "Ljava/lang/String;",
    ).map_err(|_| "Brak katalogu natywnych bibliotek")?.l()
        .map_err(|_| "Brak katalogu natywnych bibliotek")?;
    if dir.is_null() {
        return Err("Brak katalogu natywnych bibliotek".into());
    }
    let dir = env.get_string(&JString::from(dir))
        .map_err(|_| "Nieprawidłowy katalog natywny")?
        .to_string_lossy().into_owned();
    let root = PathBuf::from(dir);
    if !root.is_absolute() {
        return Err("Nieprawidłowa ścieżka natywnego katalogu".into());
    }
    Ok(root)
}

#[cfg(target_os = "android")]
fn inspect_library(path: &Path) -> Result<(), String> {
    if path.file_name().and_then(|name| name.to_str()) != Some("libllama.so") {
        return Err("Niedozwolona biblioteka modelu".into());
    }
    // dlopen uses the platform Android linker. Never invoke inference here.
    let library = open_library(path, &LoadErrors {
        missing: "APK nie zawiera wbudowanej libllama.so",
        invalid: "Niewłaściwy natywny artefakt llama.cpp",
        bad_path: "Nieprawidłowa ścieżka biblioteki",
        unavailable: "Biblioteka llama.cpp nie ładuje się na tym Androidzie",
    })?;
    const SYMBOLS: [&CStr; 5] = [
        c"llama_backend_init",
        c"llama_model_load_from_file",
        c"llama_init_from_model",
        c"llama_decode",
        c"llama_sampler_init_greedy",
    ];
    for symbol in SYMBOLS {
        if library.find(symbol).is_none() {
            return Err("Niekompatybilna biblioteka llama.cpp: brak funkcji ABI".into());
        }
    }
    Ok(())
}

/// This diagnostic alone NEVER authorizes a model or a chess assignment.
#[cfg(target_os = "android")]
#[allow(dead_code)]
pub(crate) fn probe_embedded_llama_library() -> Result<(), String> {
    let root = native_library_dir()?;
    inspect_library(&root.join("libllama.so"))
}

#[cfg(not(target_os = "android"))]
#[allow(dead_code)]
pub(crate) fn probe_embedded_llama_library() -> Result<(), String> {
    Err("Wbudowany llama.cpp jest dostępny wyłącznie w Androidzie".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn desktop_never_claims_embedded_android_llama() {
        #[cfg(not(target_os = "android"))]
        assert!(probe_embedded_llama_library().is_err());
    }
}
