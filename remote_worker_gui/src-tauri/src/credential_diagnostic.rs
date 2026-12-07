//! Passive last-published status from worker_token_state, not current authorization.
use std::sync::atomic::{AtomicU8, Ordering};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u8)]
pub(crate) enum Observation {
    None = 0,
    Saved = 1,
    LegacyUnbound = 2,
    RecordInvalid = 3,
    RecordVersionUnsupported = 4,
    EnvelopeInvalid = 5,
    KeyUnavailable = 6,
    DecryptFailed = 7,
    StorageUnavailable = 8,
    JniError = 9,
    CommitUncertain = 10,
    Unknown = 11,
}

macro_rules! payload {
    ($state:literal, $reason:literal, $observation:literal) => {
        concat!(
            r#"{"schema_version":1,"state":""#, $state,
            r#"","reason_code":""#, $reason,
            r#"","target_match":"not_applicable","observation":""#, $observation, r#""}"#
        )
    };
}

impl Observation {
    fn from_byte(value: u8) -> Self {
        match value {
            0 => Self::None,
            1 => Self::Saved,
            2 => Self::LegacyUnbound,
            3 => Self::RecordInvalid,
            4 => Self::RecordVersionUnsupported,
            5 => Self::EnvelopeInvalid,
            6 => Self::KeyUnavailable,
            7 => Self::DecryptFailed,
            8 => Self::StorageUnavailable,
            9 => Self::JniError,
            10 => Self::CommitUncertain,
            11 => Self::Unknown,
            _ => Self::None,
        }
    }

    // Kotlin's closed failure-only mapping. No Throwable text or values cross IPC.
    pub(crate) fn from_kotlin_failure(code: i32) -> Self {
        match code {
            1 => Self::CommitUncertain,
            2 => Self::EnvelopeInvalid,
            3 => Self::RecordInvalid,
            4 => Self::KeyUnavailable,
            5 => Self::DecryptFailed,
            _ => Self::Unknown,
        }
    }

    fn payload(self) -> &'static str {
        match self {
            Self::None => payload!("unavailable", "UNKNOWN", "none"),
            Self::Saved => payload!("saved", "SAVED", "last_native_read"),
            Self::LegacyUnbound => payload!("unavailable", "LEGACY_UNBOUND", "last_native_read"),
            Self::RecordInvalid => payload!("unavailable", "RECORD_INVALID", "last_native_read"),
            Self::RecordVersionUnsupported => payload!("unavailable", "RECORD_VERSION_UNSUPPORTED", "last_native_read"),
            Self::EnvelopeInvalid => payload!("unavailable", "ENVELOPE_INVALID", "last_native_read"),
            Self::KeyUnavailable => payload!("unavailable", "KEY_UNAVAILABLE", "last_native_read"),
            Self::DecryptFailed => payload!("unavailable", "DECRYPT_FAILED", "last_native_read"),
            Self::StorageUnavailable => payload!("unavailable", "STORAGE_UNAVAILABLE", "last_native_read"),
            Self::JniError => payload!("unavailable", "JNI_ERROR", "last_native_read"),
            Self::CommitUncertain => payload!("unavailable", "COMMIT_UNCERTAIN", "last_native_read"),
            Self::Unknown => payload!("unavailable", "UNKNOWN", "last_native_read"),
        }
    }
}

struct ObservationCell(AtomicU8);

impl ObservationCell {
    const fn new() -> Self {
        Self(AtomicU8::new(Observation::None as u8))
    }

    fn publish(&self, observation: Observation) {
        self.0.store(observation as u8, Ordering::Relaxed);
    }

    fn snapshot(&self) -> &'static str {
        let text = Observation::from_byte(self.0.load(Ordering::Relaxed)).payload();
        if text.len() <= 512 && text.is_ascii() {
            text
        } else {
            Observation::None.payload()
        }
    }
}

#[cfg(target_os = "android")]
static LAST_NATIVE_READ: ObservationCell = ObservationCell::new();

// Sole production caller: worker_token_state on Android.
#[cfg(target_os = "android")]
pub(crate) fn publish(observation: Observation) {
    LAST_NATIVE_READ.publish(observation);
}

// This is the entire diagnostic IPC path: an atomic read of a literal.
#[cfg(target_os = "android")]
pub(crate) fn snapshot() -> &'static str {
    LAST_NATIVE_READ.snapshot()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    #[test]
    fn exact_twelve_canonical_payloads_and_limit() {
        let cell = ObservationCell::new();
        let mut unique = BTreeSet::new();
        let mut max = 0;
        for value in 0..=11 {
            let code = Observation::from_byte(value);
            cell.publish(code);
            let text = cell.snapshot();
            let parsed: serde_json::Value = serde_json::from_str(text).unwrap();
            assert_eq!(parsed.as_object().unwrap().len(), 5);
            assert_eq!(parsed["schema_version"], 1);
            assert_eq!(parsed["target_match"], "not_applicable");
            assert_eq!(parsed["state"], if value == 1 { "saved" } else { "unavailable" });
            assert_eq!(parsed["observation"], if value == 0 { "none" } else { "last_native_read" });
            assert_eq!(parsed["reason_code"], [
                "UNKNOWN", "SAVED", "LEGACY_UNBOUND", "RECORD_INVALID",
                "RECORD_VERSION_UNSUPPORTED", "ENVELOPE_INVALID", "KEY_UNAVAILABLE",
                "DECRYPT_FAILED", "STORAGE_UNAVAILABLE", "JNI_ERROR", "COMMIT_UNCERTAIN", "UNKNOWN"
            ][value as usize]);
            assert!(text.is_ascii() && text.len() <= 512);
            assert!(unique.insert(text));
            max = max.max(text.len());
        }
        assert_eq!(unique.len(), 12);
        assert_eq!(max, 150);
        for value in 12..=u8::MAX {
            cell.0.store(value, Ordering::Relaxed);
            assert_eq!(cell.snapshot(), Observation::None.payload());
        }
    }

    #[test]
    fn native_failure_mapping_is_closed_and_never_admits() {
        for code in -10..=255 {
            let expected = match code {
                1 => Observation::CommitUncertain,
                2 => Observation::EnvelopeInvalid,
                3 => Observation::RecordInvalid,
                4 => Observation::KeyUnavailable,
                5 => Observation::DecryptFailed,
                _ => Observation::Unknown,
            };
            assert_eq!(Observation::from_kotlin_failure(code), expected);
        }
    }

    #[test]
    fn snapshot_remains_available_during_blocked_producer_and_restart_is_empty() {
        use std::{sync::mpsc, thread, time::Duration};
        let cell = ObservationCell::new();
        let (entered_tx, entered_rx) = mpsc::channel();
        let (release_tx, release_rx) = mpsc::channel();
        thread::scope(|scope| {
            let cell_ref = &cell;
            let producer = scope.spawn(move || {
                entered_tx.send(()).unwrap();
                // Model an existing blocked storage read. The diagnostic has no dependency on it.
                release_rx.recv().unwrap();
                cell_ref.publish(Observation::CommitUncertain);
            });
            entered_rx.recv_timeout(Duration::from_secs(2)).unwrap();
            assert_eq!(cell.snapshot(), Observation::None.payload());
            release_tx.send(()).unwrap();
            producer.join().unwrap();
        });
        assert_eq!(cell.snapshot(), Observation::CommitUncertain.payload());
        assert_eq!(ObservationCell::new().snapshot(), Observation::None.payload());
    }

    #[test]
    fn concurrent_publications_never_tear_payload() {
        use std::thread;
        let cell = ObservationCell::new();
        thread::scope(|scope| {
            let producer = scope.spawn(|| {
                for _ in 0..10000 {
                    cell.publish(Observation::Saved);
                    cell.publish(Observation::LegacyUnbound);
                }
            });
            for _ in 0..10000 {
                assert!([
                    Observation::None.payload(), Observation::Saved.payload(),
                    Observation::LegacyUnbound.payload()
                ].contains(&cell.snapshot()));
            }
            producer.join().unwrap();
        });
    }
}
