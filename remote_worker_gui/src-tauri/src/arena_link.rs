//! #1039: which failed job steps the phone simply tries again.
//!
//! A phone that slept, lost its network or met an Arena restart must return to
//! work without a tap. Everything not listed here still stops taking jobs.
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

pub(crate) const UNREACHABLE: &str = "Brak połączenia z Areną";
/// The Arena did not answer in time; nothing is known about the job.
const NO_ANSWER: [&str; 4] = [
    UNREACHABLE, "Przekroczono czas odczytu polecenia STOP", "Admission timeout",
    "Result delivery uncertain",
];
/// This move is over for the phone: its lease ran out or belongs to nobody.
const JOB_LOST: [&str; 9] = [
    "Brak aktywnego przydziału v4", "Przydział v4 zmienił się",
    "Brak aktywnego przydziału v5 dla silnika nord", "Przydział v5 zmienił się",
    "Brak aktywnego przydziału modelu", "Przydział modelu zmienił się podczas odczytu rejestru",
    "Arena odrzuciła nielegalny lub nieaktualny ruch",
    "Przerwano lokalne wykonanie lub upłynął jego czas", "Wykonanie anulowane",
];

pub(crate) fn unreachable(error: &str) -> bool { NO_ANSWER.contains(&error) }

/// State for the page when the step may be repeated; `None` = a real error.
pub(crate) fn retry_state(error: &str) -> Option<&'static str> {
    if unreachable(error) { Some("arena_unreachable") }
    else if JOB_LOST.contains(&error) { Some("assignment_lost") }
    else { None }
}

/// A gateway answers 5xx while the Arena restarts; 429 passes by itself.
pub(crate) fn refusal(status: reqwest::StatusCode, message: &str) -> String {
    if status.is_server_error() || status == reqwest::StatusCode::TOO_MANY_REQUESTS {
        UNREACHABLE.into()
    } else { message.into() }
}

/// An answer cut off on its way is a lost connection, not a wrong answer.
pub(crate) fn body_error(error: String, message: &str) -> String {
    if error == "Błąd odczytu HTTPS" { UNREACHABLE.into() } else { message.into() }
}

/// Repeat a STOP check while the Arena is out of reach. The move goes on being
/// computed, but without an answer it is never sent.
pub(crate) fn patient<T>(
    deadline: Instant, cancelled: &AtomicBool, pause: Duration,
    mut check: impl FnMut() -> Result<T, String>,
) -> Result<T, String> {
    loop {
        match check() {
            Err(error) if unreachable(&error) && !cancelled.load(Ordering::Acquire)
                && Instant::now() + pause < deadline => std::thread::sleep(pause),
            result => return result,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn listed_errors_exist_in_the_code_that_returns_them() {
        let sources = [include_str!("android_native_executor.rs"), include_str!("android_nord_executor.rs"),
            include_str!("android_update_coordinator.rs")].concat();
        for error in NO_ANSWER.iter().skip(1).chain(&JOB_LOST) {
            assert!(sources.contains(&format!("\"{error}\"")), "{error}");
        }
    }

    #[test]
    fn only_connection_and_lost_job_errors_are_repeated() {
        assert_eq!(retry_state(UNREACHABLE), Some("arena_unreachable"));
        assert_eq!(retry_state("Przydział v5 zmienił się"), Some("assignment_lost"));
        for error in ["insufficient_memory", "Trwa aktualizacja APK — inferencja zablokowana",
            "Arena odmówiła odczytu zadania", "Niepotwierdzone zatrzymanie silnika nord"] {
            assert_eq!(retry_state(error), None);
        }
        use reqwest::StatusCode;
        assert_eq!(refusal(StatusCode::BAD_GATEWAY, "x"), UNREACHABLE);
        assert_eq!(refusal(StatusCode::TOO_MANY_REQUESTS, "x"), UNREACHABLE);
        assert_eq!(refusal(StatusCode::UNAUTHORIZED, "x"), "x");
        assert_eq!(body_error("Błąd odczytu HTTPS".into(), "x"), UNREACHABLE);
        assert_eq!(body_error("Zbyt duża odpowiedź HTTPS".into(), "x"), "x");
    }

    #[test]
    fn stop_check_outlives_a_lost_connection_but_not_the_deadline() {
        let (running, pause) = (AtomicBool::new(false), Duration::from_millis(1));
        let later = Instant::now() + Duration::from_secs(5);
        let mut answers = vec![Ok(7), Err(UNREACHABLE.to_string()), Err(UNREACHABLE.to_string())];
        assert_eq!(patient(later, &running, pause, || answers.pop().unwrap()), Ok(7));
        let mut asked = 0;
        assert_eq!(patient::<()>(later, &running, pause, || { asked += 1; Err("Przydział v4 zmienił się".into()) }),
            Err("Przydział v4 zmienił się".into()));
        assert_eq!(asked, 1);
        assert_eq!(patient::<()>(Instant::now(), &running, pause, || Err(UNREACHABLE.into())), Err(UNREACHABLE.into()));
        assert_eq!(patient::<()>(later, &AtomicBool::new(true), pause, || Err(UNREACHABLE.into())), Err(UNREACHABLE.into()));
    }
}
