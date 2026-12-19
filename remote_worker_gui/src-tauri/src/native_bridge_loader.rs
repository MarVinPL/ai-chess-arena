//! The single `dlopen`/`dlsym` loader for app-private llama.cpp libraries.
//!
//! Issue #734 (step 3a of #504): one place declares the platform linker
//! functions, one type owns a loaded library, and one function validates the
//! packaged file before handing it to the linker. Callers still decide WHICH
//! file is loaded (only Android's own `nativeLibraryDir`), keep their own
//! user-facing messages, and own the model lifecycle. Loading a library here
//! never authorizes a model, an assignment or inference.
use std::ffi::{CStr, CString};
use std::fs;
use std::os::raw::{c_char, c_int, c_void};
use std::os::unix::ffi::OsStrExt;
use std::path::Path;
use std::ptr::NonNull;

// Same values on Android bionic and glibc.
const RTLD_NOW: c_int = 2;
const RTLD_LOCAL: c_int = 0;
/// Smaller files cannot be a real ELF shared object.
const MIN_LIBRARY_BYTES: u64 = 64;

#[link(name = "dl")]
unsafe extern "C" {
    fn dlopen(filename: *const c_char, flags: c_int) -> *mut c_void;
    fn dlsym(handle: *mut c_void, symbol: *const c_char) -> *mut c_void;
    fn dlclose(handle: *mut c_void) -> c_int;
}

/// Messages shown for each failed validation step. Every call site keeps its
/// existing wording, so this refactor changes no user-visible behaviour.
pub(crate) struct LoadErrors {
    /// The file is absent or its metadata cannot be read.
    pub(crate) missing: &'static str,
    /// Not a regular file (e.g. a symlink) or too small to be a library.
    pub(crate) invalid: &'static str,
    /// The path cannot be passed to the linker (interior NUL).
    pub(crate) bad_path: &'static str,
    /// The platform linker refused the library.
    pub(crate) unavailable: &'static str,
}

/// A handle from `dlopen`, closed exactly once on drop.
pub(crate) struct NativeLibrary(NonNull<c_void>);

impl Drop for NativeLibrary {
    fn drop(&mut self) {
        unsafe { dlclose(self.0.as_ptr()); }
    }
}

impl NativeLibrary {
    /// Address of an exported symbol, or the bridge's missing-function error.
    pub(crate) fn symbol(&self, name: &CStr) -> Result<*mut c_void, String> {
        self.find(name).ok_or_else(|| "Brak wymaganej funkcji native llama bridge".into())
    }

    /// Address of an exported symbol, if present.
    pub(crate) fn find(&self, name: &CStr) -> Option<*mut c_void> {
        let address = unsafe { dlsym(self.0.as_ptr(), name.as_ptr()) };
        (!address.is_null()).then_some(address)
    }
}

/// Validate a packaged library file and load it with `RTLD_NOW | RTLD_LOCAL`.
/// Symlinks are refused (`symlink_metadata`), so the linker opens the file the
/// check saw. No symbol is resolved and no library code is called here.
pub(crate) fn open_library(path: &Path, errors: &LoadErrors) -> Result<NativeLibrary, String> {
    let info = fs::symlink_metadata(path).map_err(|_| errors.missing.to_owned())?;
    if !info.file_type().is_file() || info.len() < MIN_LIBRARY_BYTES {
        return Err(errors.invalid.into());
    }
    let raw = CString::new(path.as_os_str().as_bytes())
        .map_err(|_| errors.bad_path.to_owned())?;
    let handle = unsafe { dlopen(raw.as_ptr(), RTLD_NOW | RTLD_LOCAL) };
    NonNull::new(handle).map(NativeLibrary).ok_or_else(|| errors.unavailable.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    const ERRORS: LoadErrors = LoadErrors {
        missing: "missing",
        invalid: "invalid",
        bad_path: "bad_path",
        unavailable: "unavailable",
    };

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "arena-bridge-loader-{}-{name}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn err(path: &Path) -> String {
        match open_library(path, &ERRORS) {
            Ok(_) => panic!("library unexpectedly loaded"),
            Err(message) => message,
        }
    }

    #[test]
    fn absent_library_reports_missing() {
        let dir = scratch("absent");
        assert_eq!(err(&dir.join("libarena_llama_bridge.so")), "missing");
    }

    #[test]
    fn directory_small_file_and_symlink_are_invalid() {
        let dir = scratch("invalid");
        assert_eq!(err(&dir), "invalid");
        let small = dir.join("small.so");
        fs::write(&small, [0u8; 63]).unwrap();
        assert_eq!(err(&small), "invalid");
        let big = dir.join("big.so");
        fs::write(&big, [0u8; 64]).unwrap();
        let link = dir.join("link.so");
        std::os::unix::fs::symlink(&big, &link).unwrap();
        assert_eq!(err(&link), "invalid");
    }

    #[test]
    fn interior_nul_never_reaches_the_linker() {
        use std::os::unix::ffi::OsStringExt;
        // Metadata of such a path fails first; the NUL check is the backstop.
        let path = PathBuf::from(std::ffi::OsString::from_vec(b"/tmp/a\0b.so".to_vec()));
        assert_eq!(err(&path), "missing");
    }

    #[test]
    fn non_elf_file_is_refused_by_the_linker() {
        let dir = scratch("not-elf");
        let fake = dir.join("libfake.so");
        fs::write(&fake, vec![b'x'; 4096]).unwrap();
        assert_eq!(err(&fake), "unavailable");
    }

    /// A real system library proves the success path and symbol lookup.
    /// Skipped only where no regular-file libc is found at these paths.
    #[test]
    fn real_library_resolves_present_and_reports_absent_symbols() {
        let candidates = [
            "/usr/lib/x86_64-linux-gnu/libc.so.6",
            "/lib/x86_64-linux-gnu/libc.so.6",
            "/usr/lib/aarch64-linux-gnu/libc.so.6",
            "/usr/lib64/libc.so.6",
        ];
        let Some(path) = candidates.iter().map(Path::new).find(|p| {
            fs::symlink_metadata(p).is_ok_and(|m| m.file_type().is_file())
        }) else {
            eprintln!("no regular-file libc found; skipping");
            return;
        };
        let library = open_library(path, &ERRORS).expect("libc loads");
        assert!(library.find(c"strlen").is_some());
        assert!(library.symbol(c"strlen").is_ok());
        assert!(library.find(c"arena_llama_no_such_symbol").is_none());
        assert_eq!(
            library.symbol(c"arena_llama_no_such_symbol").unwrap_err(),
            "Brak wymaganej funkcji native llama bridge",
        );
    }
}
