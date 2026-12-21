//! Issue #864 (step 2 of #863): the fixed list of inference engines packaged
//! in the Worker and the person's on/off choice for each of them.
//!
//! The list is compiled in: neither the Arena, a job nor the WebView can add an
//! engine, a path or a version. Integrity of the engines comes from the APK
//! signature. Turning an engine on never downloads, loads or authorizes a
//! model, and there is no fallback from one engine to another.
use crate::{android_memory_estimate, android_nord_engine, android_nord_pack};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Engine {
    LlamaCpp,
    Nord,
}

impl Engine {
    pub(crate) fn from_id(id: &str) -> Result<Self, String> {
        match id {
            "llama.cpp" => Ok(Self::LlamaCpp),
            "nord" => Ok(Self::Nord),
            _ => Err("Nieznany silnik".into()),
        }
    }

    pub(crate) fn id(self) -> &'static str {
        match self {
            Self::LlamaCpp => "llama.cpp",
            Self::Nord => "nord",
        }
    }

    fn models(self) -> &'static str {
        match self {
            Self::LlamaCpp => "Modele GGUF dopuszczone przez Arenę (jeden plik)",
            Self::Nord => "Tylko Qwen4-35B: ok. 24 GB miejsca, najlepiej 12 GB RAM",
        }
    }

    /// Exact upstream source the packaged engine is built from.
    fn source_commit(self) -> &'static str {
        match self {
            Self::LlamaCpp => android_memory_estimate::PIN,
            Self::Nord => android_nord_engine::ENGINE_SOURCE_COMMIT,
        }
    }

    /// Only llama.cpp computes Arena jobs until step 4 of #863.
    fn plays_arena(self) -> bool {
        self == Self::LlamaCpp
    }
}

/// What was observed on this phone for one engine.
pub(crate) struct Observed {
    pub(crate) packaged: bool,
    pub(crate) cpu_supported: bool,
    pub(crate) enabled: bool,
    pub(crate) model_ready: bool,
}

pub(crate) fn describe(engine: Engine, seen: &Observed) -> serde_json::Value {
    let state = if !seen.packaged {
        "not_packaged"
    } else if !seen.cpu_supported {
        "unsupported"
    } else if !seen.enabled {
        "disabled"
    } else if !seen.model_ready {
        "no_model"
    } else {
        "ready"
    };
    serde_json::json!({"id": engine.id(), "models": engine.models(),
        "source_commit": engine.source_commit(), "plays_arena": engine.plays_arena(),
        "enabled": seen.enabled, "state": state})
}

/// llama.cpp is on by default, so the file records the choice to turn it OFF.
const LLAMA_DISABLED_MARKER: &str = "llama-engine-disabled";

/// Only a missing marker means "on"; an unreadable choice keeps the engine off.
pub(crate) fn llama_enabled_in(private_dir: &Path) -> bool {
    matches!(fs::symlink_metadata(private_dir.join(LLAMA_DISABLED_MARKER)),
        Err(error) if error.kind() == ErrorKind::NotFound)
}

pub(crate) fn set_llama_enabled_in(private_dir: &Path, on: bool) -> Result<(), String> {
    let marker = private_dir.join(LLAMA_DISABLED_MARKER);
    let saved = if on {
        match fs::remove_file(&marker) {
            Err(error) if error.kind() == ErrorKind::NotFound => Ok(()),
            other => other,
        }
    } else {
        fs::write(&marker, b"1")
    };
    saved.map_err(|_| "Nie można zapisać ustawienia".into())
}

/// Change one engine's choice. The caller must own the common local operation,
/// so a choice cannot change while a job, a load or a model download runs.
pub(crate) fn set_enabled(
    _idle: &crate::android_local_llama::LocalOperationPermit,
    engine: Engine, on: bool, private_dir: &Path, nord_settings_dir: &Path,
) -> Result<(), String> {
    match engine {
        Engine::LlamaCpp => set_llama_enabled_in(private_dir, on),
        Engine::Nord => android_nord_pack::set_enabled_in(nord_settings_dir, on),
    }
}

/// nord is built for ARMv8.2-A with dotprod and fp16; without them it would crash.
#[cfg(target_os = "android")]
pub(crate) fn nord_cpu_supported() -> bool {
    std::arch::is_aarch64_feature_detected!("dotprod")
        && std::arch::is_aarch64_feature_detected!("fp16")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn tmp(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("arena-engines-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn only_packaged_engine_ids_are_accepted() {
        for engine in [Engine::LlamaCpp, Engine::Nord] {
            assert_eq!(Engine::from_id(engine.id()), Ok(engine));
            assert_eq!(engine.source_commit().len(), 40);
        }
        for id in ["", "tandem", "LLAMA.CPP", "../nord"] {
            assert!(Engine::from_id(id).is_err());
        }
    }

    #[test]
    fn llama_choice_is_on_by_default_and_survives_rereading() {
        let dir = tmp("llama");
        assert!(llama_enabled_in(&dir));
        set_llama_enabled_in(&dir, true).unwrap();
        assert!(llama_enabled_in(&dir));
        set_llama_enabled_in(&dir, false).unwrap();
        set_llama_enabled_in(&dir, false).unwrap();
        assert!(!llama_enabled_in(&dir));
        set_llama_enabled_in(&dir, true).unwrap();
        assert!(llama_enabled_in(&dir));
        // Anything that is not "missing" keeps the engine off.
        fs::create_dir(dir.join(LLAMA_DISABLED_MARKER)).unwrap();
        assert!(!llama_enabled_in(&dir));
        assert!(set_llama_enabled_in(&dir, true).is_err());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn state_reports_the_first_missing_requirement() {
        let state = |packaged, cpu_supported, enabled, model_ready| {
            describe(Engine::Nord, &Observed { packaged, cpu_supported, enabled, model_ready })
                ["state"].as_str().unwrap().to_owned()
        };
        assert_eq!(state(false, true, true, true), "not_packaged");
        assert_eq!(state(true, false, true, true), "unsupported");
        assert_eq!(state(true, true, false, true), "disabled");
        assert_eq!(state(true, true, true, false), "no_model");
        assert_eq!(state(true, true, true, true), "ready");
        let seen = Observed { packaged: true, cpu_supported: true, enabled: true, model_ready: true };
        assert_eq!(describe(Engine::Nord, &seen)["plays_arena"], false);
        assert_eq!(describe(Engine::LlamaCpp, &seen)["plays_arena"], true);
    }
}
