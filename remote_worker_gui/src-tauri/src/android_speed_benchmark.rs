//! Issue #395: how fast the downloaded GGUF model runs on this phone.
//!
//! Started only by the person, on the phone or with a panel command. No token,
//! reservation, dispatch, ranking or tournament ETA. Only while panel control is
//! allowed, the command poll carries [`report`]. One run is bounded by time
//! and by a fixed number of rounds, and holds the same permit as an Arena move,
//! so the two never overlap.
//!
//! A round is two existing workloads of the bridge: a fixed 32-token generation
//! (decode speed) and one legal move on a fixed position with the prompt used
//! for Arena jobs (prompt speed and the real time of a move). Counts are real
//! tokens reported by llama.cpp; a value that was not measured is null.
use crate::android_model_lifecycle::NativeMeasurements;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// Change it whenever the workloads or the rounds change: older runs do not compare.
pub(crate) const SCENARIO: &str = "speed-v2";
/// Position of the #890 set used for the legal move workload.
const POSITION_ID: &str = "middlegame-045";
/// The first round follows loading, the others are the repeats that are summarised.
/// A slow model gets fewer repeats, see [`TARGET_TIME`].
pub(crate) const ROUNDS: usize = 4;
/// After the first repeat a new round starts only if it should end within this time.
const TARGET_TIME: Duration = Duration::from_secs(300);
pub(crate) const TIME_LIMIT: Duration = Duration::from_secs(600);
/// One run per thread count; the Arena's count is last, so the panel, which
/// shows the newest run, shows it.
const THREAD_VARIANTS: [u32; 3] = [2, 6, 4];
const DECODE_TOKENS: u64 = 32;
const MOVE_TOKENS: u64 = 16;
const MAX_RUNS: usize = 10;
const MAX_STORE_BYTES: u64 = 256 * 1024;
pub(crate) const STOPPED: &str = "Pomiar zatrzymany";
pub(crate) const TIMED_OUT: &str = "Pomiar przekroczył limit 10 minut";

static STOP: AtomicBool = AtomicBool::new(false);
static LIVE: Mutex<Option<Live>> = Mutex::new(None);
/// Why the last series ended early, for the panel; forgotten with the process.
static LAST_ERROR: Mutex<Option<String>> = Mutex::new(None);
const MAX_ERROR_CHARS: usize = 120;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Workload { Decode, LegalMove }

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub(crate) struct Sample {
    workload: Workload,
    /// 0 is the round right after loading the model.
    round: usize,
    max_tokens: u64,
    prompt_tokens: u64,
    generated_tokens: u64,
    decoded_tokens: u64,
    prompt_duration_ms: f64,
    decode_duration_ms: f64,
    sampling_duration_ms: f64,
    tokenize_duration_ms: f64,
    context_init_duration_ms: f64,
    total_duration_ms: f64,
}

impl Sample {
    fn new(workload: Workload, round: usize, max_tokens: u64, m: &NativeMeasurements) -> Self {
        let ms = |ns: u64| ns as f64 / 1e6;
        Self { workload, round, max_tokens, prompt_tokens: m.prompt_tokens, generated_tokens: m.generated_tokens,
            decoded_tokens: m.decoded_tokens, prompt_duration_ms: ms(m.prompt_ns), decode_duration_ms: ms(m.decode_ns),
            sampling_duration_ms: ms(m.sampling_ns), tokenize_duration_ms: ms(m.tokenize_ns),
            context_init_duration_ms: ms(m.context_init_ns), total_duration_ms: ms(m.generation_total_ns) }
    }
}

/// Tokens per second of one phase only; None instead of a made-up number.
fn rate(tokens: u64, duration_ms: f64) -> Option<f64> {
    (tokens > 0 && duration_ms > 0.0).then(|| tokens as f64 * 1000.0 / duration_ms)
}

fn median(mut values: Vec<f64>) -> Option<f64> {
    if values.is_empty() { return None; }
    values.sort_by(f64::total_cmp);
    let mid = values.len() / 2;
    Some(if values.len() % 2 == 1 { values[mid] } else { (values[mid - 1] + values[mid]) / 2.0 })
}

/// Medians of the repeats. The round right after loading is left out, so a
/// stopped run without a repeat has no summary.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub(crate) struct Summary {
    repeats: usize,
    prompt_tokens_per_second: Option<f64>,
    decode_tokens_per_second: Option<f64>,
    move_duration_ms: Option<f64>,
}

fn summarise(samples: &[Sample]) -> Summary {
    let of = |workload: Workload, value: fn(&Sample) -> Option<f64>| median(samples.iter()
        .filter(|s| s.round > 0 && s.workload == workload).filter_map(value).collect());
    Summary {
        repeats: samples.iter().filter(|s| s.round > 0 && s.workload == Workload::LegalMove).count(),
        prompt_tokens_per_second: of(Workload::LegalMove, |s| rate(s.prompt_tokens, s.prompt_duration_ms)),
        decode_tokens_per_second: of(Workload::Decode, |s| rate(s.decoded_tokens, s.decode_duration_ms)),
        move_duration_ms: of(Workload::LegalMove, |s| Some(s.total_duration_ms)),
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Outcome { Completed, Stopped, TimedOut, Failed }

/// One run. Everything outside `samples` holds for the whole run.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub(crate) struct Run {
    pub(crate) schema_version: u32,
    pub(crate) measurement_id: String,
    pub(crate) sample_kind: String,
    pub(crate) scenario_version: String,
    pub(crate) observed_at_ms: u64,
    pub(crate) app_version: String,
    /// SHA-256 checked against the file before loading.
    pub(crate) model_sha256: String,
    pub(crate) model_size_bytes: u64,
    /// Build, backend, threads and context as the bridge reports them.
    pub(crate) runtime: Option<serde_json::Value>,
    pub(crate) sampler: String,
    pub(crate) outcome: Outcome,
    /// Includes the SHA-256 check of the file, as before every Arena load.
    pub(crate) load_duration_ms: Option<f64>,
    pub(crate) cancel_to_join_ms: Option<f64>,
    /// Highest VmRSS seen every 50 ms: an estimate from below, for the whole app.
    pub(crate) peak_rss_bytes: Option<u64>,
    pub(crate) thermal_before: Option<u8>,
    pub(crate) thermal_after: Option<u8>,
    pub(crate) charging: Option<bool>,
    pub(crate) samples: Vec<Sample>,
    pub(crate) summary: Summary,
}

pub(crate) fn load(path: &Path) -> Result<Vec<Run>, String> {
    const BAD: &str = "Zapis pomiarów jest uszkodzony. Usuń wyniki i zmierz ponownie.";
    let meta = match fs::symlink_metadata(path) {
        Ok(meta) => meta,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(_) => return Err("Nie można odczytać pomiarów".into()),
    };
    if !meta.is_file() || meta.len() > MAX_STORE_BYTES { return Err(BAD.into()); }
    serde_json::from_slice(&fs::read(path).map_err(|_| BAD)?).map_err(|_| BAD.into())
}

/// Newest first, a fixed number of runs.
fn append(path: &Path, run: Run) -> Result<(), String> {
    use std::io::Write;
    let mut runs = load(path)?;
    runs.insert(0, run);
    runs.truncate(MAX_RUNS);
    let bytes = serde_json::to_vec(&runs).map_err(|_| "Nie można zapisać pomiaru")?;
    let temp = path.with_extension("tmp");
    fs::File::create(&temp)
        .and_then(|mut f| f.write_all(&bytes).and_then(|_| f.sync_all()))
        .and_then(|_| fs::rename(&temp, path))
        .map_err(|_| "Nie można zapisać pomiaru".to_string())
}

pub(crate) fn clear(path: &Path) -> Result<(), String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(_) => Err("Nie można usunąć pomiarów".into()),
    }
}

#[derive(Clone, Serialize)]
pub(crate) struct Live { stage: &'static str, done: usize, total: usize, #[serde(skip)] since: Instant }

pub(crate) fn stop() { STOP.store(true, Ordering::Release); }

pub(crate) fn live() -> Option<serde_json::Value> {
    let live = LIVE.lock().ok()?.clone()?;
    let mut value = serde_json::to_value(&live).ok()?;
    value["seconds"] = live.since.elapsed().as_secs().into();
    value["stopping"] = STOP.load(Ordering::Acquire).into();
    Some(value)
}

/// What the panel shows: the round in progress and the newest run as
/// [model, seconds, outcome, repeats, move ms, prompt tok/s, decode tok/s, load ms].
/// A damaged file reads as no run. `error` is there only when the last series failed.
pub(crate) fn report(store: &Path) -> serde_json::Value {
    let rounded = |v: Option<f64>| v.map(|x| (x * 10.0).round() / 10.0);
    let run = load(store).ok().and_then(|runs| runs.into_iter().next()).map(|r| serde_json::json!([
        r.model_sha256.chars().take(8).collect::<String>(), r.observed_at_ms / 1000, r.outcome, r.summary.repeats,
        rounded(r.summary.move_duration_ms), rounded(r.summary.prompt_tokens_per_second),
        rounded(r.summary.decode_tokens_per_second), rounded(r.load_duration_ms)]));
    let mut report = serde_json::json!({"live": live().map(|l| l["done"].clone()), "run": run});
    if let Some(error) = LAST_ERROR.lock().ok().and_then(|e| e.clone()) { report["error"] = error.into(); }
    report
}

/// A stop asked for by the person is not an error.
fn remember(result: &Result<(), String>) {
    let error = result.as_ref().err().filter(|why| *why != STOPPED)
        .map(|why| why.chars().take(MAX_ERROR_CHARS).collect());
    if let Ok(mut slot) = LAST_ERROR.lock() { *slot = error; }
}

/// Clears the live view when a run ends in any way.
struct LiveScope(Instant);
impl LiveScope {
    /// The caller holds the Worker's local operation permit, so runs never overlap.
    fn begin() -> Self {
        STOP.store(false, Ordering::Release);
        let scope = Self(Instant::now());
        show("loading", 0, scope.0);
        scope
    }
}
impl Drop for LiveScope { fn drop(&mut self) { if let Ok(mut slot) = LIVE.lock() { *slot = None; } } }

fn show(stage: &'static str, done: usize, since: Instant) {
    if let Ok(mut slot) = LIVE.lock() { *slot = Some(Live { stage, done, total: ROUNDS, since }); }
}

/// Why the run must end now, if it must.
fn interruption(started: Instant) -> Option<(&'static str, Outcome)> {
    if STOP.load(Ordering::Acquire) { return Some((STOPPED, Outcome::Stopped)); }
    (started.elapsed() >= TIME_LIMIT).then_some((TIMED_OUT, Outcome::TimedOut))
}

/// Every finished generation is kept at once; an interrupted one is not.
fn measure(started: Instant, samples: &Mutex<Vec<Sample>>,
    mut ask: impl FnMut(Workload) -> Result<NativeMeasurements, String>) -> Result<(), String> {
    for round in 0..ROUNDS {
        let round_started = Instant::now();
        show("measuring", round, started);
        for (workload, max_tokens) in [(Workload::Decode, DECODE_TOKENS), (Workload::LegalMove, MOVE_TOKENS)] {
            if let Some((why, _)) = interruption(started) { return Err(why.into()); }
            let measured = ask(workload);
            if let Some((why, _)) = interruption(started) { return Err(why.into()); }
            let sample = Sample::new(workload, round, max_tokens, &measured?);
            samples.lock().map_err(|_| "Stan pomiaru niedostępny")?.push(sample);
        }
        // A slow model: fewer repeats instead of a run cut off by the time limit.
        if round > 0 && started.elapsed() + round_started.elapsed() > TARGET_TIME { break; }
    }
    show("closing", ROUNDS, started);
    Ok(())
}

/// "VmRSS:   1234 kB" of /proc/self/status, in bytes.
fn rss_bytes(status: &str) -> Option<u64> {
    let mut fields = status.lines().find_map(|line| line.strip_prefix("VmRSS:"))?.split_whitespace();
    let kib = fields.next()?.parse::<u64>().ok()?;
    if fields.next()? != "kB" { return None; }
    kib.checked_mul(1024)
}

fn position() -> Result<&'static crate::android_engine_comparison::Position, String> {
    crate::android_engine_comparison::positions()?.iter().find(|p| p.id == POSITION_ID)
        .ok_or_else(|| "Brak pozycji do pomiaru".into())
}

#[cfg(target_os = "android")]
pub(crate) mod android {
    use super::*;
    use crate::android_llama_runtime::{load_verified_embedded_model, EngineControl};
    use crate::android_local_llama::LocalGenerationPermit;
    use crate::android_model_lifecycle::{ObservedOwner, OwnerObservations};
    use crate::android_resource_gate::{platform::Gate, Operation};
    use crate::android_resource_snapshot::safety_energy;
    use std::sync::Arc;

    pub(crate) fn run(permit: LocalGenerationPermit, store: &Path, digest: String) -> Result<(), String> {
        remember(&Ok(()));
        // A stop, a timeout or a refusal ends the whole series.
        let result = THREAD_VARIANTS.into_iter()
            .try_for_each(|threads| run_once(&permit, store, digest.clone(), threads));
        remember(&result);
        result
    }

    fn run_once(permit: &LocalGenerationPermit, store: &Path, digest: String, threads: u32) -> Result<(), String> {
        // A damaged store is refused before minutes of measuring, not after.
        super::load(store)?;
        if crate::android_update_recovery::load_pending()?.is_some()
            || crate::android_update_install_journal::load()?.is_some() {
            return Err("Trwa aktualizacja aplikacji. Zmierz szybkość po niej.".into());
        }
        let root = crate::android_model_quic::android_gguf_cache_root()?;
        let size = crate::android_model_cache::open_cached(&root, &digest)?
            .and_then(|(file, _)| file.metadata().ok())
            .ok_or("Brak pobranego modelu GGUF")?.len();
        let live = LiveScope::begin();
        let started = live.0;
        let before = safety_energy(false)?;
        let samples: Arc<Mutex<Vec<Sample>>> = Arc::default();
        let runtime: Arc<Mutex<Option<serde_json::Value>>> = Arc::default();
        let observations = OwnerObservations::default();
        let control = EngineControl::begin(permit)?;
        let owner = {
            let (digest, samples, runtime, observations) =
                (digest.clone(), samples.clone(), runtime.clone(), observations.clone());
            std::thread::Builder::new().name("arena-speed".into()).spawn(move || {
                let mut gate = Gate::new()?;
                gate.plan_model(size)?;
                gate.verify(Operation::Benchmark, true)?;
                // Above the person's thread limit: this count is left out.
                if threads > 2 && !gate.allows_threads(threads) { return Ok(()); }
                let load_started = Instant::now();
                let model = load_verified_embedded_model(&digest, size, || interruption(started).is_some(), &mut gate)?;
                observations.loaded(load_started);
                let model = ObservedOwner::new(model, observations.clone());
                model.set_threads(threads)?;
                let position = position()?;
                let legal = position.legal();
                measure(started, &samples, |workload| {
                    // The person's battery, temperature and memory limits, as for a job.
                    gate.verify(Operation::Benchmark, false)?;
                    let measured = match workload {
                        Workload::Decode => model.benchmark(),
                        Workload::LegalMove => model.propose_uci(&position.fen, &legal, MOVE_TOKENS).map(|(_, m)| m),
                    }?;
                    if let Ok(mut slot) = runtime.lock() {
                        *slot = model.observe_runtime().and_then(|o| serde_json::to_value(o).ok());
                    }
                    Ok(measured)
                })
            }).map_err(|_| "Nie można uruchomić pomiaru")?
        };
        let mut peak = None;
        let joined = crate::android_native_executor::join_resource_owner(owner, &observations, &|| control.stop(), || {
            peak = peak.max(fs::read_to_string("/proc/self/status").ok().and_then(|s| rss_bytes(&s)));
            match interruption(started) { Some((why, _)) => Err(why.into()), None => Ok(()) }
        });
        control.confirm_quiescence()?;
        let result = joined.and_then(|r| r);
        let samples = samples.lock().map_err(|_| "Stan pomiaru niedostępny")?.clone();
        // Nothing measured: the reason goes to the page, not to the history.
        if samples.is_empty() { return result; }
        let outcome = match &result {
            Ok(()) => Outcome::Completed,
            Err(why) if why == STOPPED => Outcome::Stopped,
            Err(why) if why == TIMED_OUT => Outcome::TimedOut,
            Err(_) => Outcome::Failed,
        };
        let ms = |ns: Option<u64>| ns.map(|ns| ns as f64 / 1e6);
        let times = observations.snapshot();
        // Hidden app: the reading is refused and stays unknown.
        let after = safety_energy(false).ok();
        let runtime = runtime.lock().map_err(|_| "Stan pomiaru niedostępny")?.take();
        append(store, Run {
            schema_version: 1, measurement_id: crate::android_update_coordinator::random_nonce()?,
            sample_kind: "benchmark".into(), scenario_version: SCENARIO.into(),
            observed_at_ms: crate::android_update_coordinator::system_unix_ms()?,
            app_version: env!("CARGO_PKG_VERSION").into(), model_sha256: digest, model_size_bytes: size,
            runtime, sampler: "greedy".into(), outcome,
            load_duration_ms: ms(times.load_ns), cancel_to_join_ms: ms(times.cancel_to_join_ns), peak_rss_bytes: peak,
            thermal_before: before.thermal_status, thermal_after: after.and_then(|e| e.thermal_status),
            charging: before.charging, summary: summarise(&samples), samples,
        })?;
        result
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    /// STOP and LIVE are process-wide, like the single run they describe.
    static SERIAL: Mutex<()> = Mutex::new(());

    fn native(prompt: u64, decoded: u64, prompt_ms: u64, decode_ms: u64) -> NativeMeasurements {
        let ns = 1_000_000;
        NativeMeasurements::from_native([prompt, decoded, prompt_ms * ns, decode_ms * ns, decoded.max(1),
            ns, 2 * ns, ns, (prompt_ms + decode_ms + 10) * ns], 32).unwrap()
    }

    fn run(samples: Vec<Sample>, id: usize) -> Run {
        Run { schema_version: 1, measurement_id: id.to_string(), sample_kind: "benchmark".into(),
            scenario_version: SCENARIO.into(), observed_at_ms: 1, app_version: "0".into(), model_sha256: "a".repeat(64),
            model_size_bytes: 4, runtime: None, sampler: "greedy".into(), outcome: Outcome::Completed,
            load_duration_ms: Some(1.0), cancel_to_join_ms: None, peak_rss_bytes: None, thermal_before: None,
            thermal_after: None, charging: None, summary: summarise(&samples), samples }
    }

    #[test]
    fn summary_uses_real_tokens_of_the_repeats_only() {
        let _serial = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let _live = LiveScope::begin();
        let samples = Mutex::new(Vec::new());
        let mut asked = 0;
        measure(Instant::now(), &samples, |workload| {
            // The round after loading is ten times slower and must not count.
            let slow = if asked < 2 { 10 } else { 1 };
            asked += 1;
            Ok(match workload {
                Workload::Decode => native(11, 31, 100, 3100 * slow),
                Workload::LegalMove => native(200, 3, 2000 * slow, 300),
            })
        }).unwrap();
        let samples = samples.into_inner().unwrap();
        assert_eq!((asked, samples.len(), samples[0].round, samples[7].round), (8, 8, 0, 3));
        let summary = summarise(&samples);
        assert_eq!(summary, Summary { repeats: 3, prompt_tokens_per_second: Some(100.0),
            decode_tokens_per_second: Some(10.0), move_duration_ms: Some(2310.0) });
        assert_eq!(live().unwrap()["stage"], "closing");
        // Only the round after loading: no invented summary.
        assert_eq!(summarise(&samples[..2]), Summary { repeats: 0, prompt_tokens_per_second: None,
            decode_tokens_per_second: None, move_duration_ms: None });
        assert_eq!((rate(0, 5.0), rate(5, 0.0)), (None, None));
    }

    #[test]
    fn stop_time_limit_and_engine_error_end_the_run_and_keep_finished_samples() {
        let _serial = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        {
            let live_scope = LiveScope::begin();
            let samples = Mutex::new(Vec::new());
            let mut asked = 0;
            let stopped = measure(live_scope.0, &samples, |_| {
                asked += 1;
                if asked == 3 { stop(); return Err("native -11".into()); }
                Ok(native(11, 31, 1, 1))
            });
            assert_eq!(stopped.unwrap_err(), STOPPED);
            assert_eq!((asked, samples.lock().unwrap().len()), (3, 2));
            assert_eq!(live().unwrap()["stopping"], true);
        }
        assert!(live().is_none());
        let _live = LiveScope::begin(); // a new run forgets the old stop
        if let Some(old) = Instant::now().checked_sub(TIME_LIMIT) {
            let late = measure(old, &Mutex::new(Vec::new()), |_| panic!("no time left"));
            assert_eq!(late.unwrap_err(), TIMED_OUT);
        }
        // Past the target time one repeat is enough.
        if let Some(slow) = Instant::now().checked_sub(TARGET_TIME) {
            let samples = Mutex::new(Vec::new());
            measure(slow, &samples, |_| Ok(native(11, 31, 1, 1))).unwrap();
            assert_eq!(summarise(&samples.into_inner().unwrap()).repeats, 1);
        }
        let failed = measure(Instant::now(), &Mutex::new(Vec::new()), |_| Err("za gorąco".into()));
        assert_eq!(failed.unwrap_err(), "za gorąco");
    }

    #[test]
    fn store_keeps_the_newest_runs_and_refuses_a_damaged_file() {
        let path = std::env::temp_dir().join(format!("arena-speed-{}.json", std::process::id()));
        let _ = fs::remove_file(&path);
        assert!(load(&path).unwrap().is_empty());
        let samples: Vec<_> = (0..ROUNDS).flat_map(|round| [
            Sample::new(Workload::Decode, round, DECODE_TOKENS, &native(11, 31, 7, 9)),
            Sample::new(Workload::LegalMove, round, MOVE_TOKENS, &native(200, 3, 7, 9))]).collect();
        for id in 0..MAX_RUNS + 2 { append(&path, run(samples.clone(), id)).unwrap(); }
        let runs = load(&path).unwrap();
        assert_eq!((runs.len(), runs[0].measurement_id.as_str()), (MAX_RUNS, "11"));
        assert_eq!(runs[0].samples, samples);
        let sent = report(&path);
        assert_eq!((sent["run"][0].as_str(), sent["run"][2].as_str()), (Some("aaaaaaaa"), Some("completed")));
        assert_eq!(sent["run"].as_array().unwrap().len(), 8);
        assert!(sent.to_string().len() < 200);
        assert!(fs::metadata(&path).unwrap().len() < MAX_STORE_BYTES / 4);
        fs::write(&path, "{").unwrap();
        assert!(load(&path).unwrap_err().contains("uszkodzony"));
        assert!(append(&path, run(samples, 0)).is_err());
        clear(&path).unwrap();
        clear(&path).unwrap();
        assert!(load(&path).unwrap().is_empty());
    }

    #[test]
    fn report_carries_the_reason_until_the_next_run_and_no_stop() {
        let _serial = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let none = Path::new("/nonexistent/arena-speed.json");
        remember(&Err("ż".repeat(MAX_ERROR_CHARS + 5)));
        assert_eq!(report(none)["error"].as_str().unwrap().chars().count(), MAX_ERROR_CHARS);
        remember(&Err(STOPPED.into()));
        assert!(report(none).get("error").is_none());
        remember(&Err(TIMED_OUT.into()));
        remember(&Ok(()));
        assert!(report(none).get("error").is_none());
    }

    #[test]
    fn position_and_memory_reading_are_fixed() {
        let position = position().unwrap();
        let legal = position.legal();
        assert!(legal.len() > 20, "{}", legal.len());
        assert_eq!(rss_bytes("Name:\tx\nVmHWM:\t  9 kB\nVmRSS:\t  12 kB\n"), Some(12 * 1024));
        assert_eq!(rss_bytes("VmRSS:\t12 MB\n"), None);
        assert_eq!(rss_bytes("VmHWM:\t12 kB\n"), None);
    }
}
