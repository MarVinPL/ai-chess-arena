//! Internal, advisory Android evidence. No IPC and no journal mutation.
use crate::android_update_identity::{PlatformApkIdentity, WORKER_PACKAGE_ID, WORKER_SIGNING_CERT_SHA256};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum InstallHistory { FirstInstallHint, Updated, Unknown }

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Session { NoneVisible, Uncommitted(i32), Active(i32), Ambiguous }

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Outcome { NoTerminalEvidence, Pending, InstalledCandidate, FailedCandidate, Uncertain }

/// Only used for a durable pre-create intent. Never authorizes commit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum PrecommitAction { RecordCancellation(i32), Abandon(i32), Release, Blocked }

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct ExpectedInstall {
    pub(crate) session_id: i32,
    pub(crate) previous: u64,
    pub(crate) target: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct InstallEvidence {
    identity: PlatformApkIdentity,
    history: InstallHistory,
    times: (i64, i64),
    outcome: Outcome,
    expected: Option<ExpectedInstall>,
    session: Session,
    callback: Option<(i32, i32)>,
}

impl InstallEvidence {
    pub(crate) fn identity(&self) -> &PlatformApkIdentity { &self.identity }
    pub(crate) fn history(&self) -> InstallHistory { self.history }
    pub(crate) fn outcome(&self) -> Outcome { self.outcome }
    /// The running, correctly signed Worker is already the target version or a
    /// newer one, so this update is over no matter who installed it, whether
    /// Android delivered the callback or a stale session is still listed.
    /// `evaluate` has already verified the package and its signer.
    pub(crate) fn target_reached(&self, previous: u64, target: u64) -> bool {
        reached(self.identity.long_version_code, previous, target)
    }
    /// The one own session Android still lists, committed or not.
    pub(crate) fn visible_session(&self) -> Option<i32> {
        match self.session {
            Session::Uncommitted(id) | Session::Active(id) => Some(id),
            Session::NoneVisible | Session::Ambiguous => None,
        }
    }
    pub(crate) fn accepts_attested_baseline(&self, version: u64) -> bool {
        self.baseline_rejection(version).is_none()
    }
    /// The first failed baseline condition, shown to the owner (#901). No
    /// identifiers or secrets: only which Android fact blocks the baseline.
    pub(crate) fn baseline_rejection(&self, version: u64) -> Option<&'static str> {
        if self.identity.long_version_code != version {
            Some("wersja aplikacji zmieniła się w trakcie sprawdzania")
        } else if !matches!(self.history, InstallHistory::FirstInstallHint | InstallHistory::Updated) {
            Some("Android nie podał spójnych czasów instalacji aplikacji")
        } else if self.session != Session::NoneVisible {
            Some("Android ma otwartą sesję instalacji tej aplikacji")
        } else if self.callback.is_some() {
            Some("zapisany wynik wcześniejszej próby instalacji")
        } else if self.expected.is_some() {
            Some("oczekiwana instalacja z dziennika")
        } else {
            None
        }
    }
    pub(crate) fn expected(&self) -> Option<ExpectedInstall> { self.expected }
    /// No local operation and no visible session is only a diagnostic empty
    /// state, never terminal evidence or authority to release a hold. A
    /// historical callback alone must not invent a new pending operation.
    pub(crate) fn no_pending_install(&self, hold_present: bool) -> bool {
        !hold_present && self.expected.is_none() && self.session == Session::NoneVisible
    }

    pub(crate) fn creation_baseline(&self, previous: u64)
        -> Result<((i64, i64), Option<(i32, i32)>), String> {
        if !self.no_pending_install(false) || self.identity.long_version_code != previous
            || self.history == InstallHistory::Unknown
            || !self.callback.map_or(true, |(id, status)| id >= 0 && (0..=8).contains(&status))
        { return Err("Brak spójnego stanu Androida przed utworzeniem sesji".into()); }
        Ok((self.times, self.callback))
    }

    /// The caller collects a referrer-filtered session observation and must
    /// verify the durable hold and cancellation-only record before acting.
    /// A missing record proves no commit only for the new write-before-stage
    /// protocol with a checked, initialized journal (not legacy or corrupt).
    pub(crate) fn precommit_action(&self, intent: &crate::android_update_recovery::SessionIntent,
                                   cancel_id: Option<i32>) -> PrecommitAction {
        use PrecommitAction::*;
        if !intent.valid() || self.expected.is_some()
            || self.identity.long_version_code != intent.previous_version_code
            || self.times != intent.install_times || self.callback != intent.callback
        { return Blocked; }
        match (cancel_id, self.session) {
            (None, Session::NoneVisible) => RecordCancellation(-1),
            (None, Session::Uncommitted(id)) if id >= 0
                && !intent.callback.is_some_and(|(old, _)| old == id) => RecordCancellation(id),
            (Some(id), Session::Uncommitted(actual)) if id >= 0 && id == actual
                && !intent.callback.is_some_and(|(old, _)| old == id) => Abandon(id),
            (Some(id), Session::NoneVisible) if id >= -1
                && !intent.callback.is_some_and(|(old, _)| old == id) => Release,
            _ => Blocked,
        }
    }

}

fn reached(installed: u64, previous: u64, target: u64) -> bool {
    previous > 0 && target > previous && installed >= target
}

fn evaluate(identity: PlatformApkIdentity, times: (i64, i64), session: Session,
            callback: Option<(i32, i32)>, expected: Option<ExpectedInstall>)
            -> Result<InstallEvidence, String> {
    if identity.package_name != WORKER_PACKAGE_ID || identity.long_version_code == 0
        || !identity.platform_signing_verified || identity.current_signer_count != 1
        || identity.certificate_sha256 != WORKER_SIGNING_CERT_SHA256 {
        return Err("Niepotwierdzona tożsamość zainstalowanego APK".into());
    }
    let history = match times {
        (first, last) if first > 0 && first == last => InstallHistory::FirstInstallHint,
        (first, last) if first > 0 && last > first => InstallHistory::Updated,
        _ => InstallHistory::Unknown,
    };
    let outcome = match (session, callback, expected) {
        // Android may never deliver STATUS_SUCCESS to an app that replaced
        // itself; the installed version is the authoritative result.
        (_, _, Some(e)) if e.session_id >= 0
            && reached(identity.long_version_code, e.previous, e.target) => Outcome::InstalledCandidate,
        (Session::NoneVisible, None, None) => Outcome::NoTerminalEvidence,
        (Session::Active(id) | Session::Uncommitted(id), cb, Some(e)) if id >= 0 && id == e.session_id
            && e.previous > 0 && e.target > e.previous
            && identity.long_version_code == e.previous
            && (cb.is_none() || cb == Some((id, -1))) => Outcome::Pending,
        (Session::NoneVisible, Some((id, status)), Some(e))
            if id >= 0 && id == e.session_id && e.previous > 0 && e.target > e.previous => {
                match status {
                    1..=8 if identity.long_version_code == e.previous => Outcome::FailedCandidate,
                    _ => Outcome::Uncertain,
                }
            }
        _ => Outcome::Uncertain,
    };
    Ok(InstallEvidence { identity, history, times, outcome, expected, session, callback })
}

#[cfg(target_os = "android")]
pub(crate) fn collect(expected: Option<&crate::android_update_install_journal::PendingInstall>)
    -> Result<InstallEvidence, String> {
    collect_inner(expected, None)
}

#[cfg(target_os = "android")]
pub(crate) fn collect_for_intent(intent: &crate::android_update_recovery::SessionIntent)
    -> Result<InstallEvidence, String> {
    collect_inner(None, Some(&intent.referrer()?))
}

#[cfg(target_os = "android")]
fn collect_inner(expected: Option<&crate::android_update_install_journal::PendingInstall>,
                 referrer: Option<&str>) -> Result<InstallEvidence, String> {
    use crate::{android_update_package_manager as pm, android_update_package_installer as pi};
    use pi::SessionObservation as S;
    let started = std::time::Instant::now();
    let identity = pm::inspect_installed_worker_identity()?;
    let times = pm::inspect_install_times()?;
    let session = pi::observe_own_session_details_for_referrer(referrer)?;
    let callback = pi::read_callback_snapshot()?;
    // Detect observable changes during the read. This is not a lock or fence.
    if identity != pm::inspect_installed_worker_identity()?
        || times != pm::inspect_install_times()?
        || session != pi::observe_own_session_details_for_referrer(referrer)?
        || callback != pi::read_callback_snapshot()?
        || started.elapsed() > std::time::Duration::from_secs(3) {
        return Err("Stan instalatora zmienił się podczas odczytu".into());
    }
    let session = match session {
        (S::NoVisibleSession, None) => Session::NoneVisible,
        (S::Uncommitted, Some(id)) => Session::Uncommitted(id),
        (S::CommittedOrAwaitingConsent, Some(id)) => Session::Active(id),
        _ => Session::Ambiguous,
    };
    evaluate(identity, times, session, callback, expected.map(|e| ExpectedInstall {
        session_id: e.session_id, previous: e.previous_version_code, target: e.target_version_code,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn identity(version: u64) -> PlatformApkIdentity {
        PlatformApkIdentity { package_name: WORKER_PACKAGE_ID.into(), long_version_code: version,
            certificate_sha256: WORKER_SIGNING_CERT_SHA256.into(), platform_signing_verified: true,
            current_signer_count: 1 }
    }
    const E: ExpectedInstall = ExpectedInstall { session_id: 7, previous: 10, target: 11 };
    #[test]
    fn baseline_observations_require_trusted_version_and_no_installer_conflict() {
        for (times, session, callback, accepted) in [
            ((1, 1), Session::NoneVisible, None, true),
            ((1, 2), Session::NoneVisible, None, true),
            ((0, 0), Session::NoneVisible, None, false),
            ((1, 2), Session::NoneVisible, Some((7, 0)), false),
            ((1, 1), Session::Active(7), None, false),
            ((1, 1), Session::Ambiguous, None, false),
        ] {
            let observation = evaluate(identity(10), times, session, callback, None).unwrap();
            assert_eq!(observation.accepts_attested_baseline(10), accepted);
            assert_eq!(observation.baseline_rejection(10).is_none(), accepted);
            assert!(!observation.accepts_attested_baseline(11));
        }
    }

    #[test]
    fn baseline_rejection_names_the_leftover_install_callback() {
        let e = evaluate(identity(10), (1, 2), Session::NoneVisible, Some((7, 0)), None).unwrap();
        assert_eq!(e.baseline_rejection(10), Some("zapisany wynik wcześniejszej próby instalacji"));
        assert_eq!(e.baseline_rejection(11), Some("wersja aplikacji zmieniła się w trakcie sprawdzania"));
    }

    #[test]
    fn history_never_proves_clean_store() {
        for (times, history) in [((1,1), InstallHistory::FirstInstallHint),
            ((1,2), InstallHistory::Updated), ((0,0), InstallHistory::Unknown),
            ((2,1), InstallHistory::Unknown)] {
            let e = evaluate(identity(10), times, Session::NoneVisible, None, None).unwrap();
            assert_eq!(e.history(), history);
            assert_eq!(e.outcome(), Outcome::NoTerminalEvidence);
        }
    }
    #[test]
    fn missing_session_or_callback_never_confirms_update_on_the_old_version() {
        for (s,c) in [(Session::NoneVisible,None), (Session::Ambiguous,Some((7,0))),
            (Session::Active(7),Some((7,0))), (Session::NoneVisible,Some((8,0))),
            (Session::NoneVisible,Some((7,-1))), (Session::NoneVisible,Some((7,99)))] {
            let e = evaluate(identity(10),(1,2),s,c,Some(E)).unwrap();
            assert_eq!(e.outcome(), Outcome::Uncertain);
            assert!(!e.target_reached(E.previous, E.target));
        }
    }
    #[test]
    fn installed_target_or_newer_version_ends_the_update_without_a_callback() {
        for version in [11, 12] {
            for session in [Session::NoneVisible, Session::Active(7), Session::Uncommitted(7), Session::Ambiguous] {
                for callback in [None, Some((7,-1)), Some((7,0)), Some((7,4)), Some((8,0))] {
                    let e = evaluate(identity(version),(1,2),session,callback,Some(E)).unwrap();
                    assert_eq!(e.outcome(), Outcome::InstalledCandidate, "{version} {session:?} {callback:?}");
                }
            }
        }
        // The record written before the session has no journaled ID to match.
        let e = evaluate(identity(11),(1,3),Session::Uncommitted(9),None,None).unwrap();
        assert!(e.target_reached(10, 11) && !e.target_reached(11, 12));
        assert!(!e.target_reached(0, 11) && !e.target_reached(11, 11));
        assert_eq!(e.visible_session(), Some(9));
    }
    #[test]
    fn terminal_requires_matching_callback_and_version() {
        for (v,status,outcome) in [(11,0,Outcome::InstalledCandidate),(10,0,Outcome::Uncertain),
            (10,4,Outcome::FailedCandidate),(9,4,Outcome::Uncertain)] {
            assert_eq!(evaluate(identity(v),(1,2),Session::NoneVisible,Some((7,status)),Some(E))
                .unwrap().outcome(),outcome);
        }
    }
    #[test]
    fn rejects_wrong_identity_and_ambiguous_signer() {
        let mut i=identity(11); i.certificate_sha256="a".repeat(64);
        assert!(evaluate(i,(1,2),Session::NoneVisible,Some((7,0)),Some(E)).is_err());
        let mut i=identity(11); i.current_signer_count=2;
        assert!(evaluate(i,(1,2),Session::NoneVisible,Some((7,0)),Some(E)).is_err());
        let mut i=identity(11); i.package_name="other".into();
        assert!(evaluate(i,(1,2),Session::NoneVisible,Some((7,0)),Some(E)).is_err());
    }
    #[test]
    fn malformed_expectations_and_unverified_identity_block() {
        for e in [ExpectedInstall { session_id: -1, ..E },
                  ExpectedInstall { previous: 0, ..E },
                  ExpectedInstall { target: 10, ..E }] {
            assert_eq!(evaluate(identity(11),(1,2),Session::NoneVisible,Some((7,0)),Some(e))
                .unwrap().outcome(), Outcome::Uncertain);
        }
        let mut i=identity(11); i.platform_signing_verified=false;
        assert!(evaluate(i,(1,2),Session::NoneVisible,Some((7,0)),Some(E)).is_err());
        assert!(evaluate(identity(0),(1,2),Session::NoneVisible,None,None).is_err());
    }
    #[test]
    fn missing_install_journal_never_hides_an_unresolved_hold_or_session() {
        for session in [Session::NoneVisible, Session::Active(7), Session::Ambiguous] {
            for callback in [None, Some((7, 0)), Some((7, -1)), Some((8, 4))] {
                let e = evaluate(identity(10), (1, 2), session, callback, None).unwrap();
                assert!(!e.no_pending_install(true));
                assert_eq!(e.no_pending_install(false), session == Session::NoneVisible);
                assert!(!matches!(e.outcome(), Outcome::InstalledCandidate | Outcome::FailedCandidate));
            }
        }
        let e = evaluate(identity(11), (1, 2), Session::NoneVisible, Some((7, 0)), Some(E)).unwrap();
        assert!(!e.no_pending_install(false));
    }

    fn intent() -> crate::android_update_recovery::SessionIntent {
        crate::android_update_recovery::SessionIntent {
            schema_version: 1, correlation: "a".repeat(32), credential_generation: "b".repeat(32),
            release_operation_id: "c".repeat(64), apk_sha256: "d".repeat(64),
            previous_version_code: 10, target_version_code: 11, install_times: (1, 2),
            callback: Some((3, 0)),
        }
    }

    #[test]
    fn precommit_recovery_is_record_then_exact_abandon_then_release() {
        use PrecommitAction::*;
        let i = intent();
        let observe = |s| evaluate(identity(10), (1, 2), s, i.callback, None).unwrap();
        let before = observe(Session::NoneVisible);
        assert_eq!(before.creation_baseline(10).unwrap(), (i.install_times, i.callback));
        assert_eq!(before.precommit_action(&i, None), RecordCancellation(-1));
        assert_eq!(before.precommit_action(&i, Some(-1)), Release);
        let own = observe(Session::Uncommitted(7));
        assert_eq!(own.precommit_action(&i, None), RecordCancellation(7));
        assert_eq!(own.precommit_action(&i, Some(7)), Abandon(7));
        assert_eq!(before.precommit_action(&i, Some(7)), Release);
        assert_eq!(own.precommit_action(&i, Some(-1)), Blocked);
        assert_eq!(own.precommit_action(&i, Some(8)), Blocked);
        assert_eq!(observe(Session::Uncommitted(3)).precommit_action(&i, None), Blocked);
        assert_eq!(observe(Session::Uncommitted(3)).precommit_action(&i, Some(3)), Blocked);
        assert_eq!(before.precommit_action(&i, Some(-2)), Blocked);
    }

    #[test]
    fn precommit_recovery_rejects_changed_or_ambiguous_evidence() {
        use PrecommitAction::*;
        let i = intent();
        for (v,t,s,c,e) in [
            (11,(1,2),Session::NoneVisible,i.callback,None),
            (10,(1,3),Session::NoneVisible,i.callback,None),
            (10,(1,2),Session::Active(7),i.callback,None),
            (10,(1,2),Session::Ambiguous,i.callback,None),
            (10,(1,2),Session::NoneVisible,Some((7,0)),None),
            (10,(1,2),Session::Uncommitted(7),Some((7,-1)),None),
            (10,(1,2),Session::NoneVisible,None,None),
            (10,(1,2),Session::Uncommitted(7),i.callback,Some(E)),
        ] {
            let evidence = evaluate(identity(v),t,s,c,e).unwrap();
            for id in [None, Some(-1), Some(7)] {
                assert_eq!(evidence.precommit_action(&i,id),Blocked);
            }
        }
        let mut bad = identity(10); bad.current_signer_count = 2;
        assert!(evaluate(bad,(1,2),Session::NoneVisible,i.callback,None).is_err());
        let mut malformed = i.clone(); malformed.correlation = "wrong".into();
        let evidence = evaluate(identity(10),(1,2),Session::NoneVisible,i.callback,None).unwrap();
        assert_eq!(evidence.precommit_action(&malformed,None),Blocked);
        assert!(evaluate(identity(10),(1,2),Session::NoneVisible,Some((7,-1)),None)
            .unwrap().creation_baseline(10).is_err());
    }

    #[test]
    fn active_session_never_terminal_and_orphan_callback_blocks() {
        assert_eq!(evaluate(identity(10),(1,2),Session::Active(7),Some((7,-1)),Some(E))
            .unwrap().outcome(), Outcome::Pending);
        assert_eq!(evaluate(identity(10),(1,2),Session::NoneVisible,Some((7,0)),None)
            .unwrap().outcome(), Outcome::Uncertain);
    }
}
