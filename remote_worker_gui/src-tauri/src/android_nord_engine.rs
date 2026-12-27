//! Experimental, OFF-by-default adapter for the `nord` engine that runs
//! `off-grid-ai/qwen4-35b-a3b-phone` (Issue #841).
//!
//! Scope of this module (A3, Draft): a private child process speaking nord's
//! resident stdin/stdout protocol (`--serve`), an ASCII-only Qwen4 byte-level
//! BPE tokenizer read from the pinned `vocab-qwen4.gguf`, the Qwen4 chat
//! template with thinking off, and a chess move proposal that is accepted only
//! when it is a member of Arena's legal-move list.
//!
//! What this module deliberately does NOT do: no dispatch wiring, no model
//! download, no admission decision, no HTTP/LAN listener, no root, no shell,
//! no fallback to llama.cpp, and no user/job-controlled paths or arguments.
//! Nothing here is reachable from a remote job until a later, separately
//! approved stage wires it behind `ARENA_NORD_ENGINE_ENABLED` (default OFF).
//!
//! Protocol (engine/nord/main.c @ 1dab7b5): the engine prints `R ...` when the
//! model is loaded; a request is `G <max> <n> <ids...>`; the engine answers
//! `P <n> <reused> <prefill_s>`, one or more `T <ids...>`, then
//! `D <n> <decode_s> <passes> <drafted> <accepted>`; `E <msg>` reports errors
//! and `X` asks it to stop the current reply.
use std::collections::HashMap;
use std::fs::File;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Env switch for a later wiring stage. Nothing reads it to start the engine yet.
pub(crate) const ENABLE_ENV: &str = "ARENA_NORD_ENGINE_ENABLED";
/// Engine executable packaged as a native library so Android extracts it to
/// `nativeLibraryDir`, the only app location it may execute from.
pub(crate) const ENGINE_LIBRARY: &str = "libnord_engine.so";
/// Source pins the engine and pack were qualified with (A1, stage 1 on 21.12.2026).
pub(crate) const ENGINE_SOURCE_COMMIT: &str = "1dab7b50e9cab87e40d03f0a99d724f884309c66";
pub(crate) const PACK_REPO: &str = "off-grid-ai/qwen4-35b-a3b-phone";
pub(crate) const PACK_HF_REVISION: &str = "6bf182da8b0b9516ac30a249721630d3e9245f40";

const IM_START: u32 = 248045;
const IM_END: u32 = 248046;
const THINK: u32 = 248068;
const THINK_END: u32 = 248069;
const NL: u32 = 198;
const NL2: u32 = 271;
const ASSISTANT: u32 = 74455;
const FIRST_SPECIAL: u32 = 248044;

const MAX_LINE_BYTES: usize = 64 * 1024;
const MAX_REPLY_TOKENS: u32 = 16;

/// One pinned file of the text-only r13 profile.
pub(crate) struct PackFile {
    pub(crate) name: &'static str,
    pub(crate) size: u64,
    pub(crate) sha256: &'static str,
}

/// Text-only r13 profile (vision files excluded), pins from #841 A1.
pub(crate) const PACK_FILES: &[PackFile] = &[
    PackFile { name: "trunk-slim.gguf", size: 13_370_067_872, sha256: "0cefc2cb346852a1e694b6333670d3e0afee85253728286ac26460ed98327873" },
    PackFile { name: "qwen4-experts-nvq2-v3hi.nvq", size: 8_635_026_256, sha256: "da952de1b3d184cc645ccda35a4991c098fe526ae3b953b032356faa0e746871" },
    PackFile { name: "vocab-qwen4.gguf", size: 10_948_256, sha256: "cbd095fac98a2b8fb3e2783a84ddcab122ad81bf474d1837ed016ee0f9173588" },
    PackFile { name: "router-e256.gguf", size: 83_888_768, sha256: "193edf638defdd0fcc010dbd45659c5700b60186fa1c1c18a47ce5bf03a736d5" },
    PackFile { name: "d-qkv-iq4.gguf", size: 424_675_360, sha256: "64a4686ae8615c739b8de4f3e9be95d99f07c4f6e9adea5b8b2f6ccd2ee31ae3" },
    PackFile { name: "d4-hc.gguf", size: 190_229_152, sha256: "3e73d55435e96eef0873a08bfb07f9cec14b5609523922a214fbde6b48c7bedd" },
    PackFile { name: "dense-qkv.gguf", size: 412_878_880, sha256: "089e3ef74a1d0e6c8beab25c6075aca180b056fc38bc12265c3a58711fb1fbb0" },
    PackFile { name: "mtp2-exp-q2r.gguf", size: 251_658_528, sha256: "dba7f870fc81709aa46c73889251bce7cffc2ca28d2ccba32e09780f029cfa5b" },
    PackFile { name: "nord-draft-vocab.bin", size: 131_072, sha256: "42f4176da9c43e2795bedabee9e71819c9c3d0686685a775224596b3313b5ff4" },
    PackFile { name: "nord-mtp-h4s300.gguf", size: 509_894_432, sha256: "4472a8bf69b83f153dfa81c591003b8488f465a00262275605a8e0d6215ccc80" },
    PackFile { name: "nvq-rank-chat.bin", size: 40_968, sha256: "84f6402265f37352d34b2c1853bbd4a6c6ee8ac8108b3b9ed42f4db2f53a6653" },
];

/// #869: identity of the pinned pack in Arena, the SHA-256 of the same canonical
/// manifest the coordinator builds (nord_pack_manifest.py). Sorted by name.
pub(crate) fn pack_manifest_text() -> String {
    let mut files: Vec<&PackFile> = PACK_FILES.iter().collect();
    files.sort_by(|a, b| a.name.cmp(b.name));
    let mut text = format!("arena-nord-pack-v1\n{PACK_REPO}\n{PACK_HF_REVISION}\n");
    for f in files { text.push_str(&format!("{} {} {}\n", f.name, f.size, f.sha256)); }
    text
}

pub(crate) fn pack_manifest_sha256() -> String {
    use sha2::{Digest, Sha256};
    crate::hexfmt::hex(Sha256::digest(pack_manifest_text().as_bytes()))
}

/// Cheap presence check (regular file, exact size, no symlink). SHA-256 is
/// verified once when the pack is staged, not on every engine start.
pub(crate) fn verify_pack_layout(dir: &Path) -> Result<(), String> {
    for f in PACK_FILES {
        let meta = std::fs::symlink_metadata(dir.join(f.name))
            .map_err(|_| format!("Brak pliku modelu {}", f.name))?;
        if !meta.file_type().is_file() || meta.len() != f.size {
            return Err(format!("Nieprawidłowy plik modelu {}", f.name));
        }
    }
    Ok(())
}

/// Engine settings chosen by the app, never by a job. Defaults match the
/// stage-1 no-root tests on a 12 GB phone: 96 hot experts per layer was the
/// fastest that left ~2.3 GB free (8–17 s per move), 8192 context, 4 experts.
#[derive(Clone, Debug)]
pub(crate) struct EngineSettings {
    pub(crate) hot_experts: u32,
    pub(crate) context: u32,
    pub(crate) cpus: Vec<u32>,
    pub(crate) top_k_experts: u32,
}

impl Default for EngineSettings {
    fn default() -> Self {
        Self { hot_experts: 96, context: 8192, cpus: Vec::new(), top_k_experts: 4 }
    }
}

impl EngineSettings {
    fn validate(&self) -> Result<(), String> {
        if self.hot_experts > 256 || !(8192..=32768).contains(&self.context)
            || !matches!(self.top_k_experts, 4 | 8) || self.cpus.len() > 16
            || self.cpus.iter().any(|c| *c > 63) {
            return Err("Nieprawidłowe ustawienia silnika nord".into());
        }
        Ok(())
    }

    /// Fixed argument list; every path is inside the verified pack directory.
    pub(crate) fn args(&self, pack: &Path) -> Result<Vec<String>, String> {
        self.validate()?;
        let p = |name: &str| pack.join(name).to_string_lossy().into_owned();
        let dense = ["router-e256.gguf", "d4-hc.gguf", "d-qkv-iq4.gguf", "dense-qkv.gguf"]
            .iter().map(|n| p(n)).collect::<Vec<_>>().join(",");
        let mut args = vec![
            "-m".into(), p("trunk-slim.gguf"),
            "--experts".into(), p("qwen4-experts-nvq2-v3hi.nvq"),
            "--nvq-rank".into(), p("nvq-rank-chat.bin"),
            "--nvq-hot".into(), self.hot_experts.to_string(),
            "--mtp".into(), p("nord-mtp-h4s300.gguf"),
            "--mtp-experts".into(), p("mtp2-exp-q2r.gguf"),
            "--dense".into(), dense,
            "--vocab".into(), p("nord-draft-vocab.bin"),
            "--batch".into(), "64".into(),
            "--ctx".into(), self.context.to_string(),
            "--stop".into(), IM_END.to_string(),
            "--sweep".into(), "0:10:1:0:0.9".into(),
            "--serve".into(),
        ];
        if !self.cpus.is_empty() {
            args.push("--cpus".into());
            args.push(self.cpus.iter().map(u32::to_string).collect::<Vec<_>>().join(","));
        }
        Ok(args)
    }
}

// ------------------------------------------------------------------ GGUF tokenizer metadata

fn read_exact_vec(r: &mut impl Read, n: usize) -> Result<Vec<u8>, String> {
    let mut b = vec![0u8; n];
    r.read_exact(&mut b).map_err(|_| "Uszkodzony plik GGUF".to_string())?;
    Ok(b)
}
fn rd_u32(r: &mut impl Read) -> Result<u32, String> {
    Ok(u32::from_le_bytes(read_exact_vec(r, 4)?.try_into().unwrap()))
}
fn rd_u64(r: &mut impl Read) -> Result<u64, String> {
    Ok(u64::from_le_bytes(read_exact_vec(r, 8)?.try_into().unwrap()))
}
fn rd_str(r: &mut impl Read) -> Result<String, String> {
    let n = rd_u64(r)?;
    if n > 1 << 20 { return Err("Zbyt długi napis w GGUF".into()); }
    String::from_utf8(read_exact_vec(r, n as usize)?).map_err(|_| "Napis GGUF poza UTF-8".into())
}
fn scalar_size(t: u32) -> Option<usize> {
    match t { 0 | 1 | 7 => Some(1), 2 | 3 => Some(2), 4 | 5 | 6 => Some(4), 10 | 11 | 12 => Some(8), _ => None }
}
fn skip_value(r: &mut impl Read, t: u32) -> Result<(), String> {
    if let Some(n) = scalar_size(t) { read_exact_vec(r, n)?; return Ok(()); }
    match t {
        8 => { rd_str(r)?; Ok(()) }
        9 => {
            let et = rd_u32(r)?;
            let n = rd_u64(r)?;
            if n > 1 << 24 { return Err("Zbyt duża tablica GGUF".into()); }
            for _ in 0..n { skip_value(r, et)?; }
            Ok(())
        }
        _ => Err("Nieznany typ wartości GGUF".into()),
    }
}
fn read_string_array(r: &mut impl Read) -> Result<Vec<String>, String> {
    if rd_u32(r)? != 8 { return Err("Oczekiwano tablicy napisów w GGUF".into()); }
    let n = rd_u64(r)?;
    if n > 1 << 22 { return Err("Zbyt duża tablica GGUF".into()); }
    (0..n).map(|_| rd_str(r)).collect()
}

/// Qwen4 byte-level BPE, ASCII input only (chess prompts never need more).
/// Port of nordchat.c `encode`/`bpe_piece` restricted to ASCII.
pub(crate) struct Tokenizer {
    vocab: Vec<String>,
    ids: HashMap<String, u32>,
    merges: HashMap<String, usize>,
    byte_unicode: [String; 256],
    unicode_byte: HashMap<char, u8>,
}

impl Tokenizer {
    pub(crate) fn from_gguf(path: &Path) -> Result<Self, String> {
        let f = File::open(path).map_err(|_| "Brak pliku tokenizera".to_string())?;
        let mut r = BufReader::new(f);
        if read_exact_vec(&mut r, 4)? != b"GGUF" { return Err("To nie jest plik GGUF".into()); }
        if rd_u32(&mut r)? < 2 { return Err("Nieobsługiwana wersja GGUF".into()); }
        rd_u64(&mut r)?;
        let nkv = rd_u64(&mut r)?;
        if nkv > 4096 { return Err("Zbyt wiele metadanych GGUF".into()); }
        let (mut vocab, mut merges) = (None, None);
        for _ in 0..nkv {
            let key = rd_str(&mut r)?;
            let t = rd_u32(&mut r)?;
            match (key.as_str(), t) {
                ("tokenizer.ggml.tokens", 9) => vocab = Some(read_string_array(&mut r)?),
                ("tokenizer.ggml.merges", 9) => merges = Some(read_string_array(&mut r)?),
                _ => skip_value(&mut r, t)?,
            }
            if vocab.is_some() && merges.is_some() { break; }
        }
        Self::new(vocab.ok_or("Brak słownika w GGUF")?, merges.ok_or("Brak reguł BPE w GGUF")?)
    }

    pub(crate) fn new(vocab: Vec<String>, merges: Vec<String>) -> Result<Self, String> {
        if vocab.is_empty() || vocab.len() > u32::MAX as usize { return Err("Pusty słownik".into()); }
        let ids = vocab.iter().enumerate().map(|(i, s)| (s.clone(), i as u32)).collect();
        let merges = merges.into_iter().enumerate().map(|(i, s)| (s, i)).collect();
        let mut byte_unicode: [String; 256] = std::array::from_fn(|_| String::new());
        let mut unicode_byte = HashMap::new();
        let mut extra = 0u32;
        for b in 0..256u32 {
            let printable = (33..=126).contains(&b) || (161..=172).contains(&b) || (174..=255).contains(&b);
            let cp = if printable { b } else { extra += 1; 255 + extra };
            let c = char::from_u32(cp).unwrap();
            byte_unicode[b as usize] = c.to_string();
            unicode_byte.insert(c, b as u8);
        }
        Ok(Self { vocab, ids, merges, byte_unicode, unicode_byte })
    }

    fn bpe_piece(&self, piece: &[u8], out: &mut Vec<u32>) {
        let symbols: Vec<String> = piece.iter().map(|b| self.byte_unicode[*b as usize].clone()).collect();
        let whole: String = symbols.concat();
        if let Some(id) = self.ids.get(&whole) { out.push(*id); return; }
        let mut parts = symbols;
        while parts.len() > 1 {
            let best = (0..parts.len() - 1)
                .filter_map(|i| self.merges.get(&format!("{} {}", parts[i], parts[i + 1])).map(|r| (*r, i)))
                .min();
            let Some((_, i)) = best else { break };
            let joined = format!("{}{}", parts[i], parts[i + 1]);
            parts.splice(i..i + 2, [joined]);
        }
        out.extend(parts.iter().filter_map(|p| self.ids.get(p).copied()));
    }

    /// Encode plain ASCII text; never produces control tokens.
    pub(crate) fn encode(&self, text: &str) -> Result<Vec<u32>, String> {
        if !text.is_ascii() { return Err("Tokenizer nord przyjmuje tylko ASCII".into()); }
        let s = text.as_bytes();
        let (m, mut i, mut out) = (s.len(), 0usize, Vec::new());
        let is_l = |c: u8| c.is_ascii_alphabetic();
        let is_n = |c: u8| c.is_ascii_digit();
        let is_nl = |c: u8| c == b'\n' || c == b'\r';
        let is_sp = |c: u8| matches!(c, b' ' | b'\t' | b'\n' | b'\r' | 11 | 12);
        while i < m {
            let c = s[i];
            let mut e = i;
            if c == b'\'' && i + 1 < m {
                let a = s[i + 1] | 32;
                let b = if i + 2 < m { s[i + 2] | 32 } else { 0 };
                if matches!(a, b's' | b't' | b'm' | b'd') { e = i + 2; }
                else if (a == b'r' && b == b'e') || (a == b'v' && b == b'e') || (a == b'l' && b == b'l') { e = (i + 3).min(m); }
            }
            if e == i && is_l(c) { e = i + 1; while e < m && is_l(s[e]) { e += 1; } }
            else if e == i && !is_nl(c) && !is_n(c) && i + 1 < m && is_l(s[i + 1]) { e = i + 2; while e < m && is_l(s[e]) { e += 1; } }
            if e == i && is_n(c) { e = i + 1; }
            if e == i {
                let j = i + usize::from(c == b' ');
                let mut k = j;
                while k < m && !is_sp(s[k]) && !is_l(s[k]) && !is_n(s[k]) { k += 1; }
                if k > j { while k < m && is_nl(s[k]) { k += 1; } e = k; }
            }
            if e == i && is_sp(c) {
                let mut r = i;
                while r < m && is_sp(s[r]) { r += 1; }
                let last_nl = (i..r).rev().find(|k| is_nl(s[*k]));
                e = if let Some(k) = last_nl { k + 1 } else if r == m || r - i == 1 { r } else { r - 1 };
            }
            if e == i { e = i + 1; }
            self.bpe_piece(&s[i..e], &mut out);
            i = e;
        }
        Ok(out)
    }

    /// Token ids back to raw bytes; control tokens are skipped.
    pub(crate) fn decode(&self, ids: &[u32]) -> Vec<u8> {
        let mut out = Vec::new();
        for id in ids {
            if *id >= FIRST_SPECIAL { continue; }
            if let Some(tok) = self.vocab.get(*id as usize) {
                out.extend(tok.chars().filter_map(|c| self.unicode_byte.get(&c).copied()));
            }
        }
        out
    }

    /// `<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n`
    pub(crate) fn chat_prompt(&self, user_text: &str) -> Result<Vec<u32>, String> {
        let mut ids = vec![IM_START];
        ids.extend(self.encode("user")?);
        ids.push(NL);
        ids.extend(self.encode(user_text)?);
        ids.extend([IM_END, NL, IM_START, ASSISTANT, NL, THINK, NL2, THINK_END, NL2]);
        Ok(ids)
    }
}

// ------------------------------------------------------------------ chess prompt and answer

pub(crate) fn chess_prompt(fen: &str, legal_moves: &[String]) -> Result<String, String> {
    if fen.len() > 120 || fen.split(' ').count() != 6
        || !fen.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'/' | b' ' | b'-'))
        || legal_moves.is_empty() || legal_moves.len() > 256 {
        return Err("Nieprawidłowa pozycja lub lista ruchów".into());
    }
    for mv in legal_moves { crate::android_local_llama::parse_exact_uci_answer(mv)?; }
    Ok(format!(
        "You are playing chess. Position (FEN): {fen}\nLegal moves (UCI): {}\n\
Reply with exactly one legal move in UCI notation and nothing else.",
        legal_moves.join(" ")))
}

/// Accept the model's answer only as one move from Arena's legal list.
/// Tolerates a leading piece letter (`Nf3g5`) and a trailing check/mate mark
/// (`a1a8+`), both seen in the stage-1 phone test; anything else is refused.
pub(crate) fn normalize_answer(text: &str, legal_moves: &[String]) -> Result<String, String> {
    let mut t = text.trim();
    t = t.trim_end_matches(['+', '#', '.', '!', '?']);
    if t.len() >= 5 && matches!(t.as_bytes()[0], b'N' | b'B' | b'R' | b'Q' | b'K') { t = &t[1..]; }
    let mv = crate::android_local_llama::parse_exact_uci_answer(t)?;
    if !legal_moves.iter().any(|m| m == &mv) {
        return Err("Ruch jest poza listą legalnych ruchów Areny".into());
    }
    Ok(mv)
}

// ------------------------------------------------------------------ engine process

/// Measurements of one reply, as reported by the engine.
#[derive(Debug, Default, Clone, PartialEq)]
pub(crate) struct ReplyStats {
    pub(crate) prompt_tokens: u32,
    pub(crate) reused_tokens: u32,
    pub(crate) prefill_s: f64,
    pub(crate) generated: u32,
    pub(crate) decode_s: f64,
}

/// The single owner of one engine child. Dropping it stops and reaps the child.
pub(crate) struct NordEngine {
    child: Child,
    stdin: ChildStdin,
    lines: Receiver<Result<String, String>>,
    /// true until the child is reaped; guards the PID used by `KillHandle`.
    alive: Arc<Mutex<bool>>,
}

/// #869: lets a STOP supervisor kill the engine from another thread while the
/// owner thread is blocked in `generate`. It only signals while the child is
/// not yet reaped, so a recycled PID is never hit.
#[derive(Clone)]
pub(crate) struct KillHandle { pid: i32, alive: Arc<Mutex<bool>> }

impl KillHandle {
    /// The child was reaped (no process left to write or hold memory).
    pub(crate) fn reaped(&self) -> bool {
        self.alive.lock().map(|alive| !*alive).unwrap_or(false)
    }

    pub(crate) fn kill(&self) -> Result<(), String> {
        let alive = self.alive.lock().map_err(|_| "Stan silnika nord niedostępny".to_string())?;
        if *alive && self.pid > 0 {
            #[cfg(unix)]
            unsafe {
                unsafe extern "C" { fn kill(pid: i32, sig: i32) -> i32; }
                kill(-self.pid, 9);
                kill(self.pid, 9);
            }
        }
        Ok(())
    }
}

fn spawn_reader(out: impl Read + Send + 'static) -> Receiver<Result<String, String>> {
    let (tx, rx) = mpsc::sync_channel(64);
    std::thread::spawn(move || {
        let mut r = BufReader::new(out);
        loop {
            let mut buf = Vec::new();
            match r.by_ref().take(MAX_LINE_BYTES as u64 + 1).read_until(b'\n', &mut buf) {
                Ok(0) => { let _ = tx.send(Err("Silnik nord zakończył działanie".into())); return; }
                Ok(_) if buf.len() > MAX_LINE_BYTES => { let _ = tx.send(Err("Zbyt długa linia z silnika nord".into())); return; }
                Ok(_) => {
                    let line = String::from_utf8_lossy(&buf).trim_end().to_owned();
                    if tx.send(Ok(line)).is_err() { return; }
                }
                Err(_) => { let _ = tx.send(Err("Błąd odczytu z silnika nord".into())); return; }
            }
        }
    });
    rx
}

impl NordEngine {
    /// Start the engine and wait until it reports the model loaded (`R`).
    /// `engine` must be the packaged library path; `pack` the verified pack dir.
    pub(crate) fn start(engine: &Path, pack: &Path, settings: &EngineSettings, load_timeout: Duration) -> Result<Self, String> {
        let meta = std::fs::symlink_metadata(engine).map_err(|_| "Brak silnika nord".to_string())?;
        if !meta.file_type().is_file() { return Err("Nieprawidłowy plik silnika nord".into()); }
        let mut cmd = Command::new(engine);
        cmd.args(settings.args(pack)?)
            .current_dir(pack)
            .env_clear()
            .env("NORD_TOPK", settings.top_k_experts.to_string())
            .env("NORD_COLDLAST", "1")
            .env("NORD_CACHE_LIVE", "1")
            .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
        #[cfg(unix)]
        { use std::os::unix::process::CommandExt; cmd.process_group(0); }
        let mut child = cmd.spawn().map_err(|_| "Nie można uruchomić silnika nord".to_string())?;
        let stdin = child.stdin.take().ok_or("Brak wejścia silnika nord")?;
        let stdout = child.stdout.take().ok_or("Brak wyjścia silnika nord")?;
        let mut engine = Self { child, stdin, lines: spawn_reader(stdout), alive: Arc::new(Mutex::new(true)) };
        let deadline = Instant::now() + load_timeout;
        loop {
            let line = engine.next_line(deadline)?;
            if line.starts_with("R ") || line == "R" { return Ok(engine); }
            if let Some(msg) = line.strip_prefix("E ") {
                return Err(format!("Silnik nord: {}", sanitize(msg)));
            }
        }
    }

    fn next_line(&mut self, deadline: Instant) -> Result<String, String> {
        let left = deadline.saturating_duration_since(Instant::now());
        match self.lines.recv_timeout(left) {
            Ok(r) => r,
            Err(RecvTimeoutError::Timeout) => Err("Przekroczony czas odpowiedzi silnika nord".into()),
            Err(RecvTimeoutError::Disconnected) => Err("Silnik nord zakończył działanie".into()),
        }
    }

    /// One reply for prompt `ids`. On timeout the engine is asked to stop (`X`)
    /// and the caller must drop this engine: its state is no longer trusted.
    pub(crate) fn generate(&mut self, ids: &[u32], max_tokens: u32, timeout: Duration) -> Result<(Vec<u32>, ReplyStats), String> {
        if ids.is_empty() || ids.len() > 32768 || max_tokens == 0 { return Err("Nieprawidłowe zapytanie do silnika nord".into()); }
        let mut req = format!("G {} {}", max_tokens.min(MAX_REPLY_TOKENS), ids.len());
        for id in ids { req.push(' '); req.push_str(&id.to_string()); }
        req.push('\n');
        self.stdin.write_all(req.as_bytes()).and_then(|_| self.stdin.flush())
            .map_err(|_| "Silnik nord nie przyjął zapytania".to_string())?;
        let deadline = Instant::now() + timeout;
        let (mut out, mut stats, mut err) = (Vec::new(), ReplyStats::default(), None);
        loop {
            let line = match self.next_line(deadline) {
                Ok(l) => l,
                Err(e) => { let _ = self.request_stop(); return Err(e); }
            };
            let mut f = line.split_ascii_whitespace();
            match f.next() {
                Some("P") => {
                    stats.prompt_tokens = f.next().and_then(|v| v.parse().ok()).unwrap_or(0);
                    stats.reused_tokens = f.next().and_then(|v| v.parse().ok()).unwrap_or(0);
                    stats.prefill_s = f.next().and_then(|v| v.parse().ok()).unwrap_or(0.0);
                }
                Some("T") => {
                    for v in f {
                        out.push(v.parse::<u32>().map_err(|_| "Nieprawidłowy token z silnika nord".to_string())?);
                    }
                    if out.len() > 4096 { let _ = self.request_stop(); return Err("Silnik nord przekroczył limit tokenów".into()); }
                }
                Some("E") => err = Some(sanitize(line.get(2..).unwrap_or(""))),
                Some("D") => {
                    stats.generated = out.len() as u32;
                    let _ = f.next();
                    stats.decode_s = f.next().and_then(|v| v.parse().ok()).unwrap_or(0.0);
                    break;
                }
                _ => {}
            }
        }
        if out.is_empty() {
            return Err(err.map(|e| format!("Silnik nord: {e}")).unwrap_or_else(|| "Silnik nord nie wygenerował odpowiedzi".into()));
        }
        Ok((out, stats))
    }

    /// Ask the engine to stop the current reply. Not a proof of quiescence:
    /// only `shutdown` (kill + reap) is.
    pub(crate) fn request_stop(&mut self) -> Result<(), String> {
        self.stdin.write_all(b"X\n").and_then(|_| self.stdin.flush())
            .map_err(|_| "Nie można zatrzymać silnika nord".into())
    }

    pub(crate) fn kill_handle(&self) -> KillHandle {
        KillHandle { pid: self.child.id() as i32, alive: Arc::clone(&self.alive) }
    }

    /// Kill the whole process group and reap the child. Returns only after
    /// the child has exited, so its memory and file handles are released.
    pub(crate) fn shutdown(mut self) -> Result<(), String> { self.kill_and_reap() }

    fn kill_and_reap(&mut self) -> Result<(), String> {
        #[cfg(unix)]
        unsafe {
            unsafe extern "C" { fn kill(pid: i32, sig: i32) -> i32; }
            let pid = self.child.id() as i32;
            if pid > 0 { kill(-pid, 9); }
        }
        let _ = self.child.kill();
        // Hold the lock across reaping so a KillHandle cannot signal a recycled PID.
        let mut alive = self.alive.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let reaped = self.child.wait().map(|_| ()).map_err(|_| "Nie można potwierdzić zakończenia silnika nord".into());
        if reaped.is_ok() { *alive = false; }
        reaped
    }

    /// Full move proposal: prompt, generation, legal-list check.
    pub(crate) fn propose_uci(&mut self, tok: &Tokenizer, fen: &str, legal_moves: &[String], timeout: Duration)
        -> Result<(String, ReplyStats), String> {
        let ids = tok.chat_prompt(&chess_prompt(fen, legal_moves)?)?;
        let (out, stats) = self.generate(&ids, 12, timeout)?;
        let text = String::from_utf8(tok.decode(&out)).map_err(|_| "Niewłaściwy kod UTF-8 modelu".to_string())?;
        Ok((normalize_answer(&text, legal_moves)?, stats))
    }

    /// Arena move (#1035): nord has no legal-move constraint and, at temperature
    /// 0, repeats a bad answer for the same position, which would stop the game
    /// for good. Ask twice more with a note; then play a move from Arena's list.
    /// That substitute is not nord's own choice and the Arena does not mark it
    /// (Marcin's decision for the test tournament). Engine errors and timeouts
    /// still fail.
    pub(crate) fn propose_arena_uci(&mut self, tok: &Tokenizer, fen: &str, legal_moves: &[String], timeout: Duration)
        -> Result<(String, ReplyStats), String> {
        let started = Instant::now();
        let prompt = chess_prompt(fen, legal_moves)?;
        let notes = ["",
            "\nYour previous answer was not in the list. Copy one move from the list exactly.",
            "\nOutput only four or five characters: one move copied from the list."];
        let mut last = ReplyStats::default();
        for note in notes {
            let ids = tok.chat_prompt(&format!("{prompt}{note}"))?;
            let (out, stats) = self.generate(&ids, 12, timeout.saturating_sub(started.elapsed()))?;
            if let Ok(uci) = normalize_answer(&String::from_utf8_lossy(&tok.decode(&out)), legal_moves) {
                return Ok((uci, stats));
            }
            last = stats;
        }
        Ok((substitute_move(fen, legal_moves), last))
    }
}

/// Stable per position, but spread over the list: always taking the first move
/// would shuffle the same piece until a draw by repetition.
fn substitute_move(fen: &str, legal_moves: &[String]) -> String {
    let hash = fen.bytes().fold(0xcbf2_9ce4_8422_2325_u64, |h, b| (h ^ u64::from(b)).wrapping_mul(0x100_0000_01b3));
    legal_moves[(hash % legal_moves.len() as u64) as usize].clone()
}

impl Drop for NordEngine {
    fn drop(&mut self) { let _ = self.kill_and_reap(); }
}

fn sanitize(msg: &str) -> String {
    msg.chars().filter(|c| !c.is_control()).take(160).collect()
}

/// Path of the packaged engine inside Android's `nativeLibraryDir`.
pub(crate) fn engine_path(native_library_dir: &Path) -> PathBuf { native_library_dir.join(ENGINE_LIBRARY) }

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pack_identity_matches_the_coordinator_manifest() {
        // Same value as nord_pack_manifest.MANIFEST_SHA256 (tests/test_nord_arena_registration.py).
        assert_eq!(pack_manifest_sha256(), "da20b04b246c313f6e423b56bfdaf43380dcc0f1b718e7b40ea09ebc5a9b6452");
        assert!(pack_manifest_text().starts_with("arena-nord-pack-v1\noff-grid-ai/qwen4-35b-a3b-phone\n"));
    }
    use std::os::unix::fs::PermissionsExt;

    fn gguf_with_tokenizer(path: &Path, vocab: &[&str], merges: &[&str]) {
        let mut b = Vec::new();
        b.extend(b"GGUF"); b.extend(3u32.to_le_bytes()); b.extend(0u64.to_le_bytes()); b.extend(4u64.to_le_bytes());
        let s = |b: &mut Vec<u8>, x: &str| { b.extend((x.len() as u64).to_le_bytes()); b.extend(x.as_bytes()); };
        s(&mut b, "general.architecture"); b.extend(8u32.to_le_bytes()); s(&mut b, "qwen4exp");
        s(&mut b, "some.floats"); b.extend(9u32.to_le_bytes()); b.extend(6u32.to_le_bytes()); b.extend(2u64.to_le_bytes()); b.extend(1f32.to_le_bytes()); b.extend(2f32.to_le_bytes());
        s(&mut b, "tokenizer.ggml.tokens"); b.extend(9u32.to_le_bytes()); b.extend(8u32.to_le_bytes()); b.extend((vocab.len() as u64).to_le_bytes());
        for v in vocab { s(&mut b, v); }
        s(&mut b, "tokenizer.ggml.merges"); b.extend(9u32.to_le_bytes()); b.extend(8u32.to_le_bytes()); b.extend((merges.len() as u64).to_le_bytes());
        for m in merges { s(&mut b, m); }
        std::fs::write(path, b).unwrap();
    }

    fn tiny() -> Tokenizer {
        let vocab = ["e", "2", "4", "Ġ", "a", "b", "ab", "Ġab", "Ċ", "e2", "e2e4", "u", "s", "r", "us", "use", "user", "Ġe", "Ġe2"];
        let merges = ["a b", "Ġ ab", "e 2", "e2 e4", "u s", "us e", "use r", "Ġ e", "Ġe 2"];
        // "e4" is deliberately missing from vocab: merge "e2 e4" must never apply.
        Tokenizer::new(vocab.iter().map(|s| s.to_string()).collect(), merges.iter().map(|s| s.to_string()).collect()).unwrap()
    }

    #[test]
    fn reads_tokenizer_from_gguf_and_skips_other_metadata() {
        let dir = std::env::temp_dir().join(format!("nord-tok-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let p = dir.join("vocab-qwen4.gguf");
        gguf_with_tokenizer(&p, &["a", "b", "ab"], &["a b"]);
        let t = Tokenizer::from_gguf(&p).unwrap();
        assert_eq!(t.encode("ab").unwrap(), vec![2]);
        assert_eq!(t.decode(&[2]), b"ab");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn bpe_uses_lowest_rank_merges_and_space_prefix() {
        let t = tiny();
        assert_eq!(t.encode("user").unwrap(), vec![16]);
        assert_eq!(t.encode(" ab").unwrap(), vec![7]);
        assert_eq!(t.encode("e2").unwrap(), vec![0, 1], "letters and digits are separate pieces");
        assert_eq!(t.decode(&t.encode("ab ab").unwrap()), b"ab ab");
        assert!(t.encode("zażółć").is_err());
    }

    #[test]
    fn chat_prompt_matches_qwen4_template_without_thinking() {
        let t = tiny();
        let ids = t.chat_prompt("ab").unwrap();
        assert_eq!(ids, vec![IM_START, 16, NL, 6, IM_END, NL, IM_START, ASSISTANT, NL, THINK, NL2, THINK_END, NL2]);
    }

    #[test]
    fn answers_are_normalized_only_into_legal_moves() {
        let legal: Vec<String> = ["f3g5", "a1a8", "e7e8q"].iter().map(|s| s.to_string()).collect();
        assert_eq!(normalize_answer("Nf3g5", &legal).unwrap(), "f3g5");
        assert_eq!(normalize_answer(" a1a8+\n", &legal).unwrap(), "a1a8");
        assert_eq!(normalize_answer("e7e8q#", &legal).unwrap(), "e7e8q");
        assert!(normalize_answer("Ng5", &legal).is_err());
        assert!(normalize_answer("e2e4", &legal).is_err());
        assert!(normalize_answer("f3g5 because", &legal).is_err());
    }

    #[test]
    fn engine_args_are_fixed_and_settings_bounded() {
        let a = EngineSettings::default().args(Path::new("/pack")).unwrap();
        assert!(a.contains(&"--serve".to_string()));
        assert!(a.windows(2).any(|w| w[0] == "--nvq-hot" && w[1] == "96"));
        assert!(a.iter().filter(|x| x.starts_with('/')).all(|x| x.split(',').all(|p| p.starts_with("/pack/"))));
        assert!(EngineSettings { hot_experts: 300, ..Default::default() }.args(Path::new("/p")).is_err());
        assert!(EngineSettings { context: 1 << 20, ..Default::default() }.args(Path::new("/p")).is_err());
    }

    #[test]
    fn pack_layout_requires_exact_regular_files() {
        let dir = std::env::temp_dir().join(format!("nord-pack-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        assert!(verify_pack_layout(&dir).is_err());
        std::fs::remove_dir_all(dir).unwrap();
    }

    fn fake_engine(dir: &Path, body: &str) -> PathBuf {
        let p = dir.join(ENGINE_LIBRARY);
        std::fs::write(&p, format!("#!/bin/sh\n{body}\n")).unwrap();
        std::fs::set_permissions(&p, std::fs::Permissions::from_mode(0o755)).unwrap();
        p
    }

    fn tmpdir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("nord-{tag}-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn speaks_resident_protocol_and_reaps_child() {
        let dir = tmpdir("proto");
        // Echo the request size back so the test sees what was sent.
        let eng = fake_engine(&dir, r#"echo "R loaded"
while read -r cmd max n rest; do
  [ "$cmd" = G ] || continue
  echo "P $n 0 0.50"; echo "T 9 1"; echo "T 2"; echo "D 3 1.25 2 0 0"
done"#);
        let mut e = NordEngine::start(&eng, &dir, &EngineSettings::default(), Duration::from_secs(5)).unwrap();
        let (ids, st) = e.generate(&[1, 2, 3], 12, Duration::from_secs(5)).unwrap();
        assert_eq!(ids, vec![9, 1, 2]);
        assert_eq!(st, ReplyStats { prompt_tokens: 3, reused_tokens: 0, prefill_s: 0.5, generated: 3, decode_s: 1.25 });
        e.shutdown().unwrap();
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn load_error_and_timeouts_fail_closed() {
        let dir = tmpdir("err");
        let eng = fake_engine(&dir, r#"echo "E missing tensor blk.0""#);
        let err = NordEngine::start(&eng, &dir, &EngineSettings::default(), Duration::from_secs(5)).err().unwrap();
        assert!(err.contains("missing tensor"));
        let eng = fake_engine(&dir, "sleep 30");
        let t0 = Instant::now();
        assert!(NordEngine::start(&eng, &dir, &EngineSettings::default(), Duration::from_millis(300)).is_err());
        assert!(t0.elapsed() < Duration::from_secs(5), "drop must kill the sleeping child");
        let eng = fake_engine(&dir, r#"echo R; while read -r l; do :; done"#);
        let mut e = NordEngine::start(&eng, &dir, &EngineSettings::default(), Duration::from_secs(5)).unwrap();
        assert!(e.generate(&[1], 4, Duration::from_millis(200)).is_err());
        e.shutdown().unwrap();
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn full_move_proposal_checks_legal_list() {
        let dir = tmpdir("move");
        let t = tiny();
        // ids 9, 0, 2 decode to "e2" + "e" + "4" = "e2e4".
        let eng = fake_engine(&dir, r#"echo R
while read -r cmd rest; do echo "P 1 0 0.1"; echo "T 9 0 2"; echo "D 3 0.2 1 0 0"; done"#);
        let mut e = NordEngine::start(&eng, &dir, &EngineSettings::default(), Duration::from_secs(5)).unwrap();
        let fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
        let ok = e.propose_uci(&t, fen, &["e2e4".to_string(), "d2d4".to_string()], Duration::from_secs(5)).unwrap();
        assert_eq!(ok.0, "e2e4");
        assert!(e.propose_uci(&t, fen, &["d2d4".to_string()], Duration::from_secs(5)).is_err());
        assert!(e.propose_uci(&t, "bad fen", &["e2e4".to_string()], Duration::from_secs(5)).is_err());
        // The Arena path keeps the game going: the only legal move replaces "e2e4".
        let legal = ["d2d4".to_string()];
        assert_eq!(e.propose_arena_uci(&t, fen, &legal, Duration::from_secs(5)).unwrap().0, "d2d4");
        assert!(e.propose_arena_uci(&t, "bad fen", &legal, Duration::from_secs(5)).is_err());
        e.shutdown().unwrap();
        std::fs::remove_dir_all(dir).unwrap();
    }
}
