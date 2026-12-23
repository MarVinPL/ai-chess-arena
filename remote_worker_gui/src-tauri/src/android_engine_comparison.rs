//! Issue #890: compare the packaged engines on a fixed set of 200 positions.
//!
//! Every position carries a Stockfish score for each legal move, computed off
//! the phone (`scripts/build_engine_comparison_dataset.py`), so judging a move
//! is a table lookup. Each engine gets the prompt it uses for Arena jobs and
//! its answer is accepted by the same rule. The result therefore compares
//! engine + model as the Worker runs them, not the engine code alone.
//!
//! Purely local and started by the person: no token, reservation, admission,
//! dispatch or result delivery. Answers are saved after every position, so a
//! pause, a killed app or a flat battery loses at most the current one.
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::Instant;

const POSITIONS_JSONL: &str = include_str!("../engine_comparison/positions-v1.jsonl");
const DATASET_ID: &str = "engine-comparison-v1";
/// Loss of a single move counted at most (about a queen).
const MAX_LOSS_CP: i32 = 1000;
const GOOD_LOSS_CP: i32 = 20;
const BLUNDER_LOSS_CP: i32 = 200;
/// Visits the set in a fixed mixed order (coprime with 200), so a partial run
/// already covers openings, middlegames, endgames and tactics.
const ORDER_STEP: usize = 73;
const MAX_STORE_BYTES: u64 = 1024 * 1024;
pub(crate) const PAUSED: &str = "Porównanie wstrzymane";

static PAUSE: AtomicBool = AtomicBool::new(false);
static LIVE: Mutex<Option<Live>> = Mutex::new(None);

#[derive(Debug, Deserialize)]
pub(crate) struct Position {
    pub(crate) id: String,
    pub(crate) phase: String,
    pub(crate) fen: String,
    scores_cp: BTreeMap<String, i32>,
}

impl Position {
    fn best(&self) -> (&str, i32) {
        // First of the equal best moves in UCI order; ties cost nothing below.
        let mut best = ("", i32::MIN);
        for (uci, score) in &self.scores_cp { if *score > best.1 { best = (uci, *score); } }
        best
    }
    fn loss(&self, uci: &str) -> Option<i32> {
        self.scores_cp.get(uci).map(|score| (self.best().1 - score).min(MAX_LOSS_CP))
    }
    /// Expected loss of a player that picks any legal move at random.
    fn random_loss(&self) -> f64 {
        let sum: i32 = self.scores_cp.keys().filter_map(|uci| self.loss(uci)).sum();
        f64::from(sum) / self.scores_cp.len() as f64
    }
    pub(crate) fn legal(&self) -> Vec<String> { self.scores_cp.keys().cloned().collect() }
}

/// The set in the order it is played.
pub(crate) fn positions() -> Result<&'static [Position], String> {
    static SET: OnceLock<Result<Vec<Position>, String>> = OnceLock::new();
    SET.get_or_init(|| {
        let mut rows = POSITIONS_JSONL.lines()
            .map(|line| serde_json::from_str::<Position>(line).map(Some))
            .collect::<Result<Vec<_>, _>>().map_err(|_| "Uszkodzony zestaw pozycji".to_string())?;
        let n = rows.len();
        Ok((0..n).filter_map(|i| rows[i * ORDER_STEP % n].take()).collect())
    }).as_deref().map_err(Clone::clone)
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub(crate) struct Answer {
    id: String,
    /// The accepted move; absent when the answer was refused.
    uci: Option<String>,
    refusal: Option<String>,
    seconds: f64,
}

#[derive(Debug, Serialize, Deserialize)]
struct Store { dataset: String, contender: String, answers: Vec<Answer> }

/// What one engine said about one position.
pub(crate) enum Reply {
    Move(String),
    /// The model answered, but not with a legal move the Worker accepts.
    Refused(String),
    /// The engine itself failed; nothing is recorded and the run stops.
    Broken(String),
}

#[derive(Clone, Serialize)]
pub(crate) struct Live {
    contender: String,
    /// "loading", "thinking" or "closing".
    stage: &'static str,
    done: usize,
    total: usize,
    position: Option<serde_json::Value>,
    #[serde(skip)]
    since: Option<Instant>,
}

/// Contender names become file names: only fixed engine ids and hex digests.
fn store_path(dir: &Path, contender: &str) -> Result<PathBuf, String> {
    if contender.is_empty() || contender.len() > 80
        || !contender.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-') {
        return Err("Nieprawidłowa nazwa zestawu".into());
    }
    Ok(dir.join(format!("{contender}.json")))
}

fn load(dir: &Path, contender: &str) -> Result<Vec<Answer>, String> {
    let path = store_path(dir, contender)?;
    let meta = match fs::symlink_metadata(&path) {
        Ok(meta) => meta,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(_) => return Err("Nie można odczytać wyników porównania".into()),
    };
    const BAD: &str = "Zapis wyników porównania jest uszkodzony. Usuń wyniki i zacznij od nowa.";
    if !meta.is_file() || meta.len() > MAX_STORE_BYTES { return Err(BAD.into()); }
    let store: Store = serde_json::from_slice(&fs::read(&path).map_err(|_| BAD)?).map_err(|_| BAD)?;
    if store.contender != contender { return Err(BAD.into()); }
    // Answers to an older set are not comparable; the next save replaces them.
    if store.dataset != DATASET_ID { return Ok(Vec::new()); }
    Ok(store.answers)
}

fn save(dir: &Path, contender: &str, answers: &[Answer]) -> Result<(), String> {
    use std::io::Write;
    let path = store_path(dir, contender)?;
    let temp = path.with_extension("tmp");
    let store = Store { dataset: DATASET_ID.into(), contender: contender.into(), answers: answers.to_vec() };
    let bytes = serde_json::to_vec(&store).map_err(|_| "Nie można zapisać wyniku")?;
    fs::create_dir_all(dir)
        .and_then(|_| fs::File::create(&temp))
        .and_then(|mut f| f.write_all(&bytes).and_then(|_| f.sync_all()))
        .and_then(|_| fs::rename(&temp, &path))
        .map_err(|_| "Nie można zapisać wyniku porównania".to_string())
}

pub(crate) fn reset(dir: &Path, contender: &str) -> Result<(), String> {
    match fs::remove_file(store_path(dir, contender)?) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(_) => Err("Nie można usunąć wyników".into()),
    }
}

/// Every contender with saved answers, e.g. an earlier GGUF model.
pub(crate) fn saved(dir: &Path) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(dir).into_iter().flatten().flatten()
        .filter_map(|e| e.file_name().to_str()?.strip_suffix(".json").map(str::to_owned))
        .filter(|name| store_path(dir, name).is_ok())
        .collect();
    names.sort();
    names
}

pub(crate) fn pause() { PAUSE.store(true, Ordering::Release); }
pub(crate) fn pausing() -> bool { PAUSE.load(Ordering::Acquire) }

fn set_live(live: Option<Live>) { if let Ok(mut slot) = LIVE.lock() { *slot = live; } }

/// Clears the live view when a run ends in any way.
pub(crate) struct Run;
impl Run {
    /// The caller holds the Worker's local operation permit, so runs never overlap.
    pub(crate) fn begin(dir: &Path, contender: &str) -> Result<Self, String> {
        let done = load(dir, contender)?.len();
        PAUSE.store(false, Ordering::Release);
        set_live(Some(Live { contender: contender.into(), stage: "loading", done,
            total: positions()?.len(), position: None, since: Some(Instant::now()) }));
        Ok(Self)
    }
}
impl Drop for Run { fn drop(&mut self) { set_live(None); } }

pub(crate) fn live() -> Option<serde_json::Value> {
    let live = LIVE.lock().ok()?.clone()?;
    let seconds = live.since.map(|t| t.elapsed().as_secs());
    let mut value = serde_json::to_value(&live).ok()?;
    value["seconds"] = seconds.into();
    value["pausing"] = pausing().into();
    Some(value)
}

/// Play every position this contender has not answered yet.
pub(crate) fn play(dir: &Path, contender: &str, mut ask: impl FnMut(&str, &[String]) -> Reply) -> Result<(), String> {
    let set = positions()?;
    let mut answers = load(dir, contender)?;
    for position in set {
        if answers.iter().any(|a| a.id == position.id) { continue; }
        if pausing() { return Err(PAUSED.into()); }
        let started = Instant::now();
        set_live(Some(Live { contender: contender.into(), stage: "thinking", done: answers.len(), total: set.len(),
            position: Some(serde_json::json!({"id": position.id, "phase": position.phase, "fen": position.fen})),
            since: Some(started) }));
        let reply = ask(&position.fen, &position.legal());
        // A pause stops the engine mid-answer: ask this position again later.
        if pausing() { return Err(PAUSED.into()); }
        let (uci, refusal) = match reply {
            Reply::Move(uci) if position.scores_cp.contains_key(&uci) => (Some(uci), None),
            Reply::Move(_) => (None, Some("Ruch jest poza listą legalnych ruchów".to_string())),
            Reply::Refused(why) => (None, Some(why)),
            Reply::Broken(why) => return Err(why),
        };
        answers.push(Answer { id: position.id.clone(), uci, refusal, seconds: started.elapsed().as_secs_f64() });
        save(dir, contender, &answers)?;
    }
    set_live(Some(Live { contender: contender.into(), stage: "closing", done: answers.len(), total: set.len(),
        position: None, since: Some(Instant::now()) }));
    Ok(())
}

// ------------------------------------------------------------------ report for the panel

/// The Arena reads at most 2048 bytes of a poll, so only a few short rows go.
const REPORT_RUNS: usize = 6;
const REPORT_NAME: usize = 22;

/// Progress and summary of every contender, without positions or moves. A row is
/// [name, done, total, accepted, good, blunders, mean loss, random loss, median
/// seconds]; a damaged file is just [name]. The running contender comes first.
pub(crate) fn report(dir: &Path) -> serde_json::Value {
    let short = |name: &str| name.chars().take(REPORT_NAME).collect::<String>();
    let live = live();
    let running = live.as_ref().and_then(|l| l["contender"].as_str()).map(str::to_owned);
    let mut names = saved(dir);
    names.sort_by_key(|name| Some(name) != running.as_ref());
    let rounded = |v: &serde_json::Value| v.as_f64().map(|x| (x * 10.0).round() / 10.0);
    let runs: Vec<_> = names.iter().take(REPORT_RUNS).map(|name| match results(dir, name) {
        Ok(r) => serde_json::json!([short(name), r["done"], r["total"], r["accepted"], r["good"], r["blunders"],
            rounded(&r["mean_loss"]), rounded(&r["random_loss"]), rounded(&r["median_seconds"])]),
        Err(_) => serde_json::json!([short(name)]),
    }).collect();
    serde_json::json!({"runs": runs,
        "live": live.map(|l| serde_json::json!([short(l["contender"].as_str().unwrap_or("")), l["done"]]))})
}

// ------------------------------------------------------------------ results

fn mean(values: &[f64]) -> Option<f64> {
    (!values.is_empty()).then(|| values.iter().sum::<f64>() / values.len() as f64)
}

fn median(mut values: Vec<f64>) -> Option<f64> {
    if values.is_empty() { return None; }
    values.sort_by(f64::total_cmp);
    let mid = values.len() / 2;
    Some(if values.len() % 2 == 1 { values[mid] } else { (values[mid - 1] + values[mid]) / 2.0 })
}

/// Summary and move list of one contender, ready for display.
pub(crate) fn results(dir: &Path, contender: &str) -> Result<serde_json::Value, String> {
    let set = positions()?;
    let answers = load(dir, contender)?;
    let mut losses = Vec::new();
    let mut random = Vec::new();
    let mut phases: BTreeMap<&str, Vec<f64>> = BTreeMap::new();
    let mut moves = Vec::new();
    for answer in &answers {
        let Some(position) = set.iter().find(|p| p.id == answer.id) else { continue };
        let loss = answer.uci.as_deref().and_then(|uci| position.loss(uci));
        if let Some(loss) = loss {
            losses.push(f64::from(loss));
            // Same positions as the model's mean, or the baseline would not compare.
            random.push(position.random_loss());
            phases.entry(&position.phase).or_default().push(f64::from(loss));
        }
        moves.push(serde_json::json!({"id": position.id, "phase": position.phase, "fen": position.fen,
            "uci": answer.uci, "refusal": answer.refusal, "seconds": answer.seconds,
            "best": position.best().0, "loss": loss}));
    }
    let count = |test: &dyn Fn(f64) -> bool| losses.iter().filter(|l| test(**l)).count();
    Ok(serde_json::json!({
        "contender": contender, "total": set.len(), "done": moves.len(), "accepted": losses.len(),
        "good": count(&|l| l <= f64::from(GOOD_LOSS_CP)), "blunders": count(&|l| l >= f64::from(BLUNDER_LOSS_CP)),
        "mean_loss": mean(&losses), "random_loss": mean(&random),
        "median_seconds": median(answers.iter().map(|a| a.seconds).collect()),
        "phase_loss": phases.into_iter().map(|(k, v)| (k, mean(&v))).collect::<BTreeMap<_, _>>(),
        "moves": moves,
    }))
}

/// Paired comparison on the positions both contenders answered with a legal
/// move. A negative difference means that `a` lost fewer centipawns.
pub(crate) fn compare(dir: &Path, a: &str, b: &str) -> Result<serde_json::Value, String> {
    let (first, second) = (load(dir, a)?, load(dir, b)?);
    let mut diffs = Vec::new();
    let mut same = 0;
    for position in positions()? {
        let uci = |answers: &[Answer]| answers.iter().find(|x| x.id == position.id).and_then(|x| x.uci.clone());
        let (Some(x), Some(y)) = (uci(&first), uci(&second)) else { continue };
        let (Some(lx), Some(ly)) = (position.loss(&x), position.loss(&y)) else { continue };
        same += usize::from(x == y);
        diffs.push(f64::from(lx - ly));
    }
    let interval = bootstrap_interval(&diffs);
    Ok(serde_json::json!({"a": a, "b": b, "positions": diffs.len(), "same_move": same,
        "a_better": diffs.iter().filter(|d| **d < 0.0).count(),
        "b_better": diffs.iter().filter(|d| **d > 0.0).count(),
        "mean_difference": mean(&diffs), "low": interval.map(|i| i.0), "high": interval.map(|i| i.1)}))
}

/// 95% percentile bootstrap of the mean, with a fixed seed so that the screen
/// shows the same numbers every time. None below 20 pairs: too few to judge.
fn bootstrap_interval(values: &[f64]) -> Option<(f64, f64)> {
    const ROUNDS: usize = 2000;
    if values.len() < 20 { return None; }
    let mut state = 0x9e37_79b9_7f4a_7c15u64;
    let mut next = || { state ^= state << 13; state ^= state >> 7; state ^= state << 17; state };
    let n = values.len() as u64;
    let mut means: Vec<f64> = (0..ROUNDS)
        .map(|_| (0..n).map(|_| values[(next() % n) as usize]).sum::<f64>() / n as f64)
        .collect();
    means.sort_by(f64::total_cmp);
    Some((means[ROUNDS * 25 / 1000], means[ROUNDS * 975 / 1000 - 1]))
}

// ------------------------------------------------------------------ engines on the phone

#[cfg(target_os = "android")]
pub(crate) mod android {
    use super::*;
    use crate::android_local_llama::LocalGenerationPermit;
    use crate::android_model_lifecycle::OwnerObservations;
    use crate::android_native_executor::join_resource_owner;
    use std::sync::Arc;
    use std::thread;
    use std::time::Duration;

    pub(crate) const NORD: &str = "nord-r13";
    const LOAD_TIMEOUT: Duration = Duration::from_secs(900);
    const MOVE_TIMEOUT: Duration = Duration::from_secs(600);

    pub(crate) fn llama_contender(digest: &str) -> String { format!("llama-{digest}") }

    fn require_no_update() -> Result<(), String> {
        if crate::android_update_recovery::load_pending()?.is_some()
            || crate::android_update_install_journal::load()?.is_some() {
            return Err("Trwa aktualizacja aplikacji. Uruchom porównanie po niej.".into());
        }
        Ok(())
    }

    /// Wait for the engine thread; a pause signals the engine and joins it.
    fn supervise(owner: thread::JoinHandle<Result<(), String>>, signal: &impl Fn() -> Result<(), String>) -> Result<(), String> {
        join_resource_owner(owner, &OwnerObservations::default(), signal,
            || if pausing() { Err(PAUSED.into()) } else { Ok(()) })?
    }

    pub(crate) fn run_nord(permit: LocalGenerationPermit, dir: &Path, engine: PathBuf, pack: PathBuf) -> Result<(), String> {
        use crate::android_nord_engine::{chess_prompt, normalize_answer, EngineSettings, KillHandle, NordEngine, Tokenizer};
        let _permit = permit;
        let _busy = crate::android_nord_pack::acquire()?;
        require_no_update()?;
        if !crate::android_nord_pack::is_complete(&pack) { return Err("Model Qwen4 nie jest jeszcze pobrany i sprawdzony".into()); }
        crate::android_nord_executor::shutdown_session()?;
        crate::android_nord_pack::set_operation("Porównanie silników");
        let _run = Run::begin(dir, NORD)?;
        let kill: Arc<Mutex<Option<KillHandle>>> = Arc::new(Mutex::new(None));
        let (owner_kill, dir) = (Arc::clone(&kill), dir.to_path_buf());
        let owner = thread::Builder::new().name("arena-compare".into()).spawn(move || {
            let tok = Tokenizer::from_gguf(&pack.join("vocab-qwen4.gguf"))?;
            let mut nord = NordEngine::start(&engine, &pack, &EngineSettings::default(), LOAD_TIMEOUT)?;
            *owner_kill.lock().map_err(|_| "Stan silnika nord niedostępny")? = Some(nord.kill_handle());
            let played = play(&dir, NORD, |fen, legal| {
                let answer = chess_prompt(fen, legal).and_then(|text| tok.chat_prompt(&text))
                    .and_then(|ids| nord.generate(&ids, 12, MOVE_TIMEOUT));
                match answer {
                    Err(why) => Reply::Broken(why),
                    Ok((out, _)) => match normalize_answer(&String::from_utf8_lossy(&tok.decode(&out)), legal) {
                        Ok(uci) => Reply::Move(uci),
                        Err(why) => Reply::Refused(why),
                    },
                }
            });
            nord.shutdown()?;
            played
        }).map_err(|_| "Nie można uruchomić porównania")?;
        // Before the handle exists `play` itself sees the pause after loading.
        supervise(owner, &|| match &*kill.lock().map_err(|_| "Stan silnika nord niedostępny".to_string())? {
            Some(handle) => handle.kill(),
            None => Ok(()),
        })
    }

    pub(crate) fn run_llama(permit: LocalGenerationPermit, dir: &Path, digest: String) -> Result<(), String> {
        use crate::android_llama_runtime::{load_verified_embedded_model, EngineControl, GENERATION_FAILED};
        use crate::android_resource_gate::{platform::Gate, Operation};
        require_no_update()?;
        let root = crate::android_model_quic::android_gguf_cache_root()?;
        let size = crate::android_model_cache::open_cached(&root, &digest)?
            .and_then(|(file, _)| file.metadata().ok())
            .ok_or("Brak pobranego modelu GGUF")?.len();
        let contender = llama_contender(&digest);
        // One nord process may still be warm from an Arena game (about 5 GB RAM).
        crate::android_nord_executor::shutdown_session()?;
        let _run = Run::begin(dir, &contender)?;
        let control = EngineControl::begin(&permit)?;
        let dir = dir.to_path_buf();
        let owner = thread::Builder::new().name("arena-compare".into()).spawn(move || {
            let mut gate = Gate::new()?;
            gate.plan_model(size)?;
            gate.verify(Operation::Inference, true)?;
            let model = load_verified_embedded_model(&digest, size, pausing, &mut gate)?;
            play(&dir, &contender, |fen, legal| {
                // The person's battery, temperature and memory limits, as for a job.
                if let Err(why) = gate.verify(Operation::Inference, false) { return Reply::Broken(why); }
                match model.propose_uci(fen, legal, 16) {
                    Ok((uci, _)) => Reply::Move(uci),
                    Err(why) if why == GENERATION_FAILED || !model.is_open() => Reply::Broken(why),
                    Err(why) => Reply::Refused(why),
                }
            })
        }).map_err(|_| "Nie można uruchomić porównania")?;
        let outcome = supervise(owner, &|| control.stop());
        control.confirm_quiescence()?;
        outcome
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    /// PAUSE and LIVE are process-wide, like the single run they describe.
    static SERIAL: Mutex<()> = Mutex::new(());

    struct Temp(PathBuf);
    impl Drop for Temp { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }
    fn temp(tag: &str) -> Temp {
        Temp(std::env::temp_dir().join(format!("arena-compare-{tag}-{}", std::process::id())))
    }
    fn best(fen: &str) -> String {
        positions().unwrap().iter().find(|p| p.fen == fen).unwrap().best().0.to_string()
    }

    #[test]
    fn report_is_short_and_carries_no_moves() {
        let _serial = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let dir = temp("report");
        let name = format!("llama-{}", "0123456789abcdef".repeat(4));
        play(&dir.0, &name, |fen, _| Reply::Move(best(fen))).unwrap();
        set_live(None); // normally cleared by the Run guard
        fs::write(dir.0.join("nord-r13.json"), "not json").unwrap();
        let report = report(&dir.0);
        assert_eq!(report["live"], serde_json::Value::Null);
        assert_eq!(report["runs"][0][0], "llama-0123456789abcdef");
        assert_eq!(report["runs"][0][1], 200);
        assert_eq!(report["runs"][0].as_array().unwrap().len(), 9);
        assert_eq!(report["runs"][1], serde_json::json!(["nord-r13"]));
        assert!(report.to_string().len() < 200);
    }

    #[test]
    fn set_is_complete_mixed_and_accepted_by_both_prompts() {
        let set = positions().unwrap();
        assert_eq!(set.len(), 200);
        let ids: std::collections::BTreeSet<_> = set.iter().map(|p| &p.id).collect();
        assert_eq!(ids.len(), 200);
        for phase in ["opening", "middlegame", "endgame", "tactical"] {
            assert!(set[..40].iter().any(|p| p.phase == phase), "{phase} missing from the first 40");
        }
        for p in set {
            crate::android_nord_engine::chess_prompt(&p.fen, &p.legal()).unwrap();
            assert_eq!(p.loss(p.best().0), Some(0));
            assert!(p.random_loss() > 0.0 && p.loss("a1a1").is_none());
        }
    }

    #[test]
    fn run_saves_every_answer_resumes_and_pauses_without_recording() {
        let _serial = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let dir = temp("resume");
        let mut asked = 0;
        {
            let _run = Run::begin(&dir.0, "nord-r13").unwrap();
            let paused = play(&dir.0, "nord-r13", |fen, legal| {
                asked += 1;
                let shown = live().unwrap();
                assert_eq!(shown["position"]["fen"], fen);
                assert_eq!((shown["stage"].as_str(), shown["done"].as_u64()), (Some("thinking"), Some(asked - 1)));
                match asked {
                    1 => Reply::Move(best(fen)),
                    2 => Reply::Refused("Model nie zwrócił jednoznacznego ruchu UCI".into()),
                    3 => Reply::Move("a1a1".into()),
                    _ => { pause(); Reply::Move(legal[0].clone()) }
                }
            });
            assert_eq!(paused.unwrap_err(), PAUSED);
        }
        assert!(live().is_none());
        let r = results(&dir.0, "nord-r13").unwrap();
        assert_eq!((r["done"].as_u64(), r["accepted"].as_u64(), r["good"].as_u64()), (Some(3), Some(1), Some(1)));
        assert_eq!(r["mean_loss"].as_f64(), Some(0.0));

        // The next run continues with the interrupted position and stops on a broken engine.
        let _run = Run::begin(&dir.0, "nord-r13").unwrap();
        let mut resumed = Vec::new();
        let broken = play(&dir.0, "nord-r13", |fen, _| {
            resumed.push(fen.to_string());
            if resumed.len() == 3 { Reply::Broken("Silnik nord zakończył działanie".into()) } else { Reply::Move(best(fen)) }
        });
        assert_eq!(broken.unwrap_err(), "Silnik nord zakończył działanie");
        assert_eq!(resumed[0], positions().unwrap()[3].fen);
        assert_eq!(load(&dir.0, "nord-r13").unwrap().len(), 5);
        play(&dir.0, "nord-r13", |fen, _| Reply::Move(best(fen))).unwrap();
        play(&dir.0, "nord-r13", |_, _| panic!("everything is answered")).unwrap();
        assert_eq!(saved(&dir.0), ["nord-r13"]);
        reset(&dir.0, "nord-r13").unwrap();
        assert!(saved(&dir.0).is_empty());
    }

    #[test]
    fn paired_comparison_finds_the_better_player() {
        let _serial = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        PAUSE.store(false, Ordering::Release);
        let dir = temp("paired");
        play(&dir.0, "nord-r13", |fen, _| Reply::Move(best(fen))).unwrap();
        // Picks the first legal move and refuses every tenth answer.
        let mut n = 0;
        play(&dir.0, "llama-00", |_, legal| {
            n += 1;
            if n % 10 == 0 { Reply::Refused("x".into()) } else { Reply::Move(legal[0].clone()) }
        }).unwrap();
        let c = compare(&dir.0, "nord-r13", "llama-00").unwrap();
        assert_eq!(c["positions"].as_u64(), Some(180));
        assert_eq!(c["b_better"].as_u64(), Some(0));
        let (low, mid, high) = (c["low"].as_f64().unwrap(), c["mean_difference"].as_f64().unwrap(), c["high"].as_f64().unwrap());
        assert!(low < mid && mid < high && high < 0.0, "{low} {mid} {high}");
        let r = results(&dir.0, "llama-00").unwrap();
        assert_eq!((r["done"].as_u64(), r["accepted"].as_u64()), (Some(200), Some(180)));
        assert!(r["random_loss"].as_f64().unwrap() > 100.0);
        assert!(bootstrap_interval(&[1.0; 19]).is_none());
    }

    #[test]
    fn damaged_or_foreign_store_is_refused_and_names_stay_in_the_directory() {
        let dir = temp("store");
        fs::create_dir_all(&dir.0).unwrap();
        fs::write(dir.0.join("nord-r13.json"), b"{").unwrap();
        assert!(load(&dir.0, "nord-r13").unwrap_err().contains("uszkodzony"));
        for name in ["", "../x", "a/b", "A", "a.b"] { assert!(store_path(&dir.0, name).is_err(), "{name}"); }
        save(&dir.0, "llama-00", &[]).unwrap();
        let text = fs::read_to_string(dir.0.join("llama-00.json")).unwrap();
        fs::write(dir.0.join("llama-01.json"), &text).unwrap();
        assert!(load(&dir.0, "llama-01").is_err());
        fs::write(dir.0.join("llama-00.json"), text.replace(DATASET_ID, "older-set")).unwrap();
        assert!(load(&dir.0, "llama-00").unwrap().is_empty());
    }
}
