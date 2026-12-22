//! Local Android APK identity policy. No Javascript inputs, no installer.
//!
//! The Android platform bridge MUST obtain both records from PackageManager:
//! - installed app: getPackageInfo(packageName, GET_SIGNING_CERTIFICATES)
//! - staged APK: getPackageArchiveInfo(path, GET_SIGNING_CERTIFICATES)
//! - getLongVersionCode() for both.
//!
//! IMPORTANT: compare the actual *current* signing certificates from
//! SigningInfo.getApkContentsSigners(), not manifest text, release metadata,
//! the untrusted APK file name, or a server-provided fingerprint.
//! Fail closed for missing/ambiguous signers and key rotation until the
//! Android platform implementation can validate rotation independently.

/// The separate test app (#913), built by worker-qwen4-test-apk.yml with
/// `ARENA_TEST_APP_UPDATES=1`. It has its own package and key, so its journals
/// accept exactly that identity. Official builds never set the flag.
pub(crate) const TEST_APP: bool = match option_env!("ARENA_TEST_APP_UPDATES") {
    Some(value) => matches!(value.as_bytes(), b"1"),
    None => false,
};

pub(crate) const WORKER_PACKAGE_ID: &str = if TEST_APP {
    "pl.marvin.aichessarena.worker.nord"
} else {
    "pl.marvin.aichessarena.worker"
};
// Fingerprint of the existing main-branch Android signing key, not a new key.
// CI verifies this same fingerprint against WORKER_ANDROID_DEBUG_KEYSTORE_B64.
// NEVER use this pinned value as a replacement for OS PackageManager validation.
pub(crate) const WORKER_SIGNING_CERT_SHA256: &str = if TEST_APP {
    "2bb4991bf7a7ed699c849224c52ec84fad39baa61b0e69157e3e44adfa658e37"
} else {
    "3f0449ec3a2399ec669cce2dcbd6aa7262671345dfb983c33e2cadf4d1b0da12"
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct PlatformApkIdentity {
    pub(crate) package_name: String,
    pub(crate) long_version_code: u64,
    /// SHA-256 fingerprint of the sole DER-encoded current signing certificate.
    pub(crate) certificate_sha256: String,
    /// True only if Android PackageManager obtained and verified signing data.
    pub(crate) platform_signing_verified: bool,
    /// Number of current APK signers reported by the OS.
    pub(crate) current_signer_count: usize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum IdentityCheck {
    Verified,
    InvalidPackage,
    InvalidVersion,
    UnverifiedSignature,
    InvalidSigner,
    SigningCertificateMismatch,
}

fn valid_sha256_fingerprint(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b|
        b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// This function is a *necessary*, not sufficient, prerequisite to install.
/// No path, version or certificate supplied from the Tauri frontend can be
/// accepted as PlatformApkIdentity. The Android bridge remains required.
pub(crate) fn check_platform_apk_identity(
    installed: &PlatformApkIdentity,
    candidate: &PlatformApkIdentity,
) -> IdentityCheck {
    if installed.package_name != WORKER_PACKAGE_ID ||
        candidate.package_name != WORKER_PACKAGE_ID {
        return IdentityCheck::InvalidPackage;
    }
    if installed.long_version_code == 0 ||
        candidate.long_version_code <= installed.long_version_code {
        return IdentityCheck::InvalidVersion;
    }
    if !installed.platform_signing_verified || !candidate.platform_signing_verified {
        return IdentityCheck::UnverifiedSignature;
    }
    if installed.current_signer_count != 1 || candidate.current_signer_count != 1 ||
        !valid_sha256_fingerprint(&installed.certificate_sha256) ||
        !valid_sha256_fingerprint(&candidate.certificate_sha256) {
        return IdentityCheck::InvalidSigner;
    }
    // The installed certificate AND the staged certificate must match the
    // established Worker release key. Two matching attacker certificates are
    // not enough; reject even if they agree with each other.
    if installed.certificate_sha256 != WORKER_SIGNING_CERT_SHA256 ||
        candidate.certificate_sha256 != WORKER_SIGNING_CERT_SHA256 {
        return IdentityCheck::SigningCertificateMismatch;
    }
    IdentityCheck::Verified
}

/// Independently confirm the installed APK after an updater-triggered
/// restart. An app version string or webview-provided value is never proof.
#[allow(dead_code)]
pub(crate) fn installed_update_matches_journal(
    installed: &PlatformApkIdentity,
    previous_version_code: u64,
    target_version_code: u64,
) -> bool {
    previous_version_code > 0
        && target_version_code > previous_version_code
        && installed.package_name == WORKER_PACKAGE_ID
        && installed.long_version_code == target_version_code
        && installed.platform_signing_verified
        && installed.current_signer_count == 1
        && installed.certificate_sha256 == WORKER_SIGNING_CERT_SHA256
}

#[cfg(test)]
mod tests {
    use super::*;

    fn record(version: u64) -> PlatformApkIdentity {
        PlatformApkIdentity {
            package_name: WORKER_PACKAGE_ID.to_owned(),
            long_version_code: version,
            certificate_sha256: WORKER_SIGNING_CERT_SHA256.to_owned(),
            platform_signing_verified: true,
            current_signer_count: 1,
        }
    }

    #[test]
    fn confirms_update_from_android_installed_version_and_original_signer() {
        assert!(installed_update_matches_journal(&record(1001), 1000, 1001));
        assert!(!installed_update_matches_journal(&record(1000), 1000, 1001));
        assert!(!installed_update_matches_journal(&record(1002), 1000, 1001));
        assert!(!installed_update_matches_journal(&record(1001), 1001, 1001));
        let mut unsigned = record(1001);
        unsigned.platform_signing_verified = false;
        assert!(!installed_update_matches_journal(&unsigned, 1000, 1001));
        let mut wrong = record(1001);
        wrong.certificate_sha256 = "a".repeat(64);
        assert!(!installed_update_matches_journal(&wrong, 1000, 1001));
        wrong = record(1001);
        wrong.package_name = "pl.other.worker".into();
        assert!(!installed_update_matches_journal(&wrong, 1000, 1001));
    }

    #[test]
    fn allows_only_newer_identically_signed_worker() {
        assert_eq!(check_platform_apk_identity(&record(100), &record(101)),
                   IdentityCheck::Verified);
    }

    #[test]
    fn rejects_wrong_installed_or_candidate_package() {
        let mut installed = record(100);
        installed.package_name = "pl.other.worker".into();
        assert_eq!(check_platform_apk_identity(&installed, &record(101)),
                   IdentityCheck::InvalidPackage);
        let mut candidate = record(101);
        candidate.package_name = "pl.other.worker".into();
        assert_eq!(check_platform_apk_identity(&record(100), &candidate),
                   IdentityCheck::InvalidPackage);
    }

    #[test]
    fn rejects_equal_lower_or_zero_version_code() {
        for (installed, candidate) in [(100, 100), (100, 99), (0, 1),
                                       (100, 0)] {
            assert_eq!(check_platform_apk_identity(&record(installed), &record(candidate)),
                       IdentityCheck::InvalidVersion);
        }
    }

    #[test]
    fn rejects_missing_platform_authentication() {
        let mut candidate = record(101);
        candidate.platform_signing_verified = false;
        assert_eq!(check_platform_apk_identity(&record(100), &candidate),
                   IdentityCheck::UnverifiedSignature);
        let mut installed = record(100);
        installed.platform_signing_verified = false;
        assert_eq!(check_platform_apk_identity(&installed, &record(101)),
                   IdentityCheck::UnverifiedSignature);
    }

    #[test]
    fn rejects_multiple_missing_or_malformed_current_signers() {
        for count in [0, 2, 3] {
            let mut candidate = record(101);
            candidate.current_signer_count = count;
            assert_eq!(check_platform_apk_identity(&record(100), &candidate),
                       IdentityCheck::InvalidSigner);
        }
        for digest in ["".to_owned(), "x".to_owned(), "A".repeat(64), "0".repeat(63)] {
            let mut candidate = record(101);
            candidate.certificate_sha256 = digest.into();
            assert_eq!(check_platform_apk_identity(&record(100), &candidate),
                       IdentityCheck::InvalidSigner);
        }
    }

    #[test]
    fn rejects_two_matching_but_untrusted_certificates() {
        let mut installed = record(100);
        installed.certificate_sha256 = "a".repeat(64);
        let mut candidate = record(101);
        candidate.certificate_sha256 = "a".repeat(64);
        assert_eq!(check_platform_apk_identity(&installed, &candidate),
                   IdentityCheck::SigningCertificateMismatch);
    }

    #[test]
    fn rejects_when_only_installed_certificate_differs_from_pinned_key() {
        let mut installed = record(100);
        installed.certificate_sha256 = "b".repeat(64);
        assert_eq!(check_platform_apk_identity(&installed, &record(101)),
                   IdentityCheck::SigningCertificateMismatch);
    }

    #[test]
    fn rejects_changed_certificate_even_when_release_hash_matches() {
        let mut candidate = record(101);
        candidate.certificate_sha256 = "b".repeat(64);
        assert_eq!(check_platform_apk_identity(&record(100), &candidate),
                   IdentityCheck::SigningCertificateMismatch);
    }
}
