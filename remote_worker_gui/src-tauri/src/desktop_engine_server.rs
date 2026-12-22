//! Desktop adapter for a chess-move engine that runs as a separate local HTTP
//! server with an OpenAI-compatible API (Issue #868, step W1).
//!
//! One adapter, one short [`EngineProfile`] per engine. This step ships only
//! the llama.cpp profile (`llama-server`). The module owns the child process,
//! its descendants, the loopback client and the confirmed STOP.
//!
//! What this module deliberately does NOT do: no download and no SHA-256 check
//! of the engine or model (step W2), no UI, no dispatch of Arena jobs, no
//! remote address, no job-controlled paths or arguments, and no fallback to
//! another engine. Nothing in the app calls it yet.
use std::ffi::OsString;
use std::net::{Ipv4Addr, TcpListener};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

const MAX_RESPONSE_BYTES: usize = 64 * 1024;
const POLL: Duration = Duration::from_millis(100);
const PROBE_TIMEOUT: Duration = Duration::from_secs(5);
/// Longest wait for the operating system to confirm that every process is gone.
const STOP_TIMEOUT: Duration = Duration::from_secs(10);
/// A UCI move is at most 5 characters; the rest is headroom for token splits.
const MAX_MOVE_TOKENS: u32 = 16;
const STOPPED: &str = "Silnik został zatrzymany";

/// What differs between engines that share the OpenAI-compatible API.
pub(crate) struct EngineProfile {
    pub(crate) id: &'static str,
    /// Command line for one model on `127.0.0.1:port`.
    args: fn(&LaunchSpec, u16) -> Vec<OsString>,
    /// Environment variable with the session key, so that the key never
    /// appears in the process list.
    key_env: &'static str,
    /// Answers 503 while the model loads and 200 when it is ready.
    health_path: &'static str,
    /// The server accepts a GBNF `grammar` next to the OpenAI fields.
    grammar: bool,
}

/// Flags checked against llama.cpp 055a5ff6 (b13527), the version pinned for Android.
pub(crate) static LLAMA_SERVER: EngineProfile = EngineProfile {
    id: "llama.cpp",
    args: llama_server_args,
    key_env: "LLAMA_API_KEY",
    health_path: "/health",
    grammar: true,
};

fn llama_server_args(spec: &LaunchSpec, port: u16) -> Vec<OsString> {
    let mut args: Vec<OsString> = vec![
        "--model".into(), spec.model.clone().into(),
        "--alias".into(), spec.model_sha256.clone().into(),
        "--host".into(), Ipv4Addr::LOCALHOST.to_string().into(),
        "--port".into(), port.to_string().into(),
        "--ctx-size".into(), spec.context.to_string().into(),
        "--parallel".into(), "1".into(),
        "--reasoning".into(), "off".into(),
        "--offline".into(), "--no-ui".into(), "--no-slots".into(),
    ];
    if let Some(layers) = spec.gpu_layers {
        args.extend(["--gpu-layers".into(), layers.to_string().into()]);
    }
    args
}

/// Chosen by the app, never by a job.
#[derive(Clone, Debug)]
pub(crate) struct LaunchSpec {
    pub(crate) executable: PathBuf,
    pub(crate) model: PathBuf,
    /// Advertised as the model name. A routing check, not proof of the file bytes.
    pub(crate) model_sha256: String,
    pub(crate) context: u32,
    /// `None` leaves the decision to the engine.
    pub(crate) gpu_layers: Option<u32>,
}

impl LaunchSpec {
    fn validate(&self) -> Result<(), String> {
        require_file(&self.executable, "silnika")?;
        require_file(&self.model, "modelu")?;
        if !crate::android_local_llama::valid_hex_sha256(&self.model_sha256)
            || !(512..=131_072).contains(&self.context)
            || self.gpu_layers.is_some_and(|n| n > 999) {
            return Err("Nieprawidłowe ustawienia silnika".into());
        }
        Ok(())
    }
}

fn require_file(path: &Path, what: &str) -> Result<(), String> {
    let regular = path.is_absolute()
        && std::fs::symlink_metadata(path).is_ok_and(|m| m.file_type().is_file());
    if regular { Ok(()) } else { Err(format!("Brak pliku {what}")) }
}

/// One position. Arena checks legality again after the Worker answers.
pub(crate) struct MoveRequest<'a> {
    pub(crate) fen: &'a str,
    pub(crate) legal_moves: &'a [String],
    pub(crate) elimination: bool,
    pub(crate) timeout: Duration,
}

impl MoveRequest<'_> {
    fn body(&self, profile: &EngineProfile, model: &str) -> Result<Value, String> {
        if self.fen.len() > 120 || self.fen.split(' ').count() != 6
            || !self.fen.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'/' | b' ' | b'-'))
            || self.legal_moves.is_empty() || self.legal_moves.len() > 256 {
            return Err("Nieprawidłowa pozycja lub lista ruchów".into());
        }
        for mv in self.legal_moves {
            // Also keeps quotes out of the grammar below; no surrounding whitespace allowed.
            if crate::android_local_llama::parse_exact_uci_answer(mv)? != *mv {
                return Err("Nieprawidłowa pozycja lub lista ruchów".into());
            }
        }
        let rules = if self.elimination {
            "You are playing Elimination Chess. Capturing the opposing king ends the game; check and checkmate do not restrict moves."
        } else {
            "You are playing standard chess."
        };
        let mut body = json!({
            "model": model,
            "messages": [{"role": "user", "content": format!(
                "{rules} Choose exactly ONE move from this legal list and output only its UCI.\nFEN: {}\nLegal UCI moves: {}",
                self.fen, self.legal_moves.join(", "))}],
            "temperature": 0.0,
            "max_tokens": MAX_MOVE_TOKENS,
            "stream": false,
        });
        if profile.grammar {
            let moves = self.legal_moves.iter().map(|m| format!("\"{m}\"")).collect::<Vec<_>>();
            body["grammar"] = json!(format!("root ::= {}", moves.join(" | ")));
        }
        Ok(body)
    }

    fn accept(&self, response: &Value) -> Result<String, String> {
        let content = response.pointer("/choices/0/message/content").and_then(Value::as_str)
            .ok_or("Silnik nie zwrócił tekstu ruchu")?;
        let mv = crate::android_local_llama::parse_exact_uci_answer(content)?;
        if !self.legal_moves.contains(&mv) {
            return Err("Model wybrał ruch poza listą legalnych ruchów Areny".into());
        }
        Ok(mv)
    }
}

/// The single owner of one engine server and all its descendants.
///
/// `G` is the guard that keeps other local operations out; the app passes
/// `android_local_llama::LocalOperationPermit`. It is released only after the
/// operating system confirms that every process is gone. If that cannot be
/// confirmed, the guard is never released, so no second engine can start
/// until the Worker restarts.
pub(crate) struct EngineServer<G> {
    profile: &'static EngineProfile,
    model: String,
    base_url: String,
    key: String,
    client: reqwest::Client,
    stopping: AtomicBool,
    owned: Mutex<Option<(ProcessTree, G)>>,
}

impl<G> EngineServer<G> {
    /// Start the process. Call [`Self::wait_ready`] next; [`Self::stop`] works at any time.
    pub(crate) fn launch(profile: &'static EngineProfile, spec: &LaunchSpec, guard: G) -> Result<Self, String> {
        spec.validate()?;
        let client = crate::tls::client_builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(3))
            .build().map_err(|_| "Brak klienta lokalnego silnika")?;
        let mut key = [0u8; 32];
        getrandom::fill(&mut key).map_err(|_| "Brak losowego klucza sesji")?;
        let key: String = key.iter().map(|b| format!("{b:02x}")).collect();
        let port = free_loopback_port()?;
        let mut cmd = Command::new(&spec.executable);
        cmd.args((profile.args)(spec, port))
            // Inherited LLAMA_ARG_* and proxy variables could change the engine's behaviour.
            .env_clear()
            .envs(inherited_environment())
            .env(profile.key_env, &key)
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        if let Some(dir) = spec.executable.parent() { cmd.current_dir(dir); }
        let tree = ProcessTree::spawn(cmd)?;
        Ok(Self {
            profile,
            model: spec.model_sha256.clone(),
            base_url: format!("http://{}:{port}", Ipv4Addr::LOCALHOST),
            key,
            client,
            stopping: AtomicBool::new(false),
            owned: Mutex::new(Some((tree, guard))),
        })
    }

    /// Wait until the engine reports the requested model as loaded. After an
    /// error the caller must stop this server.
    pub(crate) async fn wait_ready(&self, timeout: Duration) -> Result<(), String> {
        let deadline = Instant::now() + timeout;
        let models = loop {
            self.require_running()?;
            let health = self.client.get(format!("{}{}", self.base_url, self.profile.health_path))
                .timeout(PROBE_TIMEOUT).send().await;
            if health.is_ok_and(|r| r.status() == reqwest::StatusCode::OK) {
                // Only our engine knows the key. A refusal can come from another
                // program that took the port first, so keep watching the process.
                let request = self.client.get(format!("{}/v1/models", self.base_url)).timeout(PROBE_TIMEOUT);
                if let Ok(models) = self.send(request).await { break models; }
            }
            if Instant::now() >= deadline {
                return Err("Silnik nie wczytał modelu w limicie czasu".into());
            }
            tokio::time::sleep(POLL).await;
        };
        if !crate::android_local_llama::model_alias_matches(&models, &self.model) {
            return Err("Silnik wczytał inny model niż wybrany".into());
        }
        // Another program may have taken the port before the engine did.
        self.require_running()
    }

    /// Ask for one move. Only an exact member of the legal list is accepted.
    pub(crate) async fn propose_move(&self, request: &MoveRequest<'_>) -> Result<String, String> {
        let body = request.body(self.profile, &self.model)?;
        self.require_running()?;
        let http = self.client.post(format!("{}/v1/chat/completions", self.base_url))
            .timeout(request.timeout).json(&body);
        let response = self.send(http).await?;
        self.require_running()?;
        request.accept(&response)
    }

    async fn send(&self, request: reqwest::RequestBuilder) -> Result<Value, String> {
        let failed = |message: &str| {
            if self.stopping.load(Ordering::SeqCst) { STOPPED.to_owned() } else { message.to_owned() }
        };
        let mut response = request.bearer_auth(&self.key).send().await
            .map_err(|_| failed("Silnik nie odpowiedział w limicie czasu"))?;
        if !response.status().is_success() {
            return Err(failed("Silnik odrzucił żądanie"));
        }
        let mut body = Vec::new();
        while let Some(chunk) = response.chunk().await
            .map_err(|_| failed("Nie można odczytać odpowiedzi silnika"))? {
            if chunk.len() > MAX_RESPONSE_BYTES - body.len() {
                return Err("Zbyt duża odpowiedź silnika".into());
            }
            body.extend_from_slice(&chunk);
        }
        serde_json::from_slice(&body).map_err(|_| "Silnik zwrócił nieprawidłowy JSON".into())
    }

    fn require_running(&self) -> Result<(), String> {
        if self.stopping.load(Ordering::SeqCst) { return Err(STOPPED.into()); }
        let mut owned = self.owned.lock().unwrap_or_else(|e| e.into_inner());
        let (tree, _) = owned.as_mut().ok_or(STOPPED)?;
        if tree.root_running() { Ok(()) } else { Err("Silnik zakończył działanie".into()) }
    }

    /// Kill the engine with all descendants and wait for confirmation. Blocks
    /// for up to [`STOP_TIMEOUT`]; safe to repeat and to call during a request.
    pub(crate) fn stop(&self) -> Result<(), String> {
        self.stopping.store(true, Ordering::SeqCst);
        let mut owned = self.owned.lock().unwrap_or_else(|e| e.into_inner());
        if let Some((tree, _)) = owned.as_mut() {
            tree.kill_and_confirm(STOP_TIMEOUT)?;
            *owned = None;
        }
        Ok(())
    }
}

impl<G> Drop for EngineServer<G> {
    fn drop(&mut self) {
        if self.stop().is_err() {
            let owned = self.owned.get_mut().unwrap_or_else(|e| e.into_inner());
            if let Some((_tree, guard)) = owned.take() { std::mem::forget(guard); }
        }
    }
}

fn free_loopback_port() -> Result<u16, String> {
    TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).and_then(|l| l.local_addr())
        .map(|a| a.port()).map_err(|_| "Brak wolnego portu lokalnego".into())
}

/// The few variables Windows programs and GPU drivers need. No `PATH`.
fn inherited_environment() -> impl Iterator<Item = (&'static str, OsString)> {
    ["SystemRoot", "SystemDrive", "windir", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "ProgramData"]
        .into_iter().filter_map(|name| std::env::var_os(name).map(|value| (name, value)))
}

/// A child process together with everything it starts.
struct ProcessTree {
    child: Child,
    group: group::Group,
}

impl ProcessTree {
    fn spawn(mut cmd: Command) -> Result<Self, String> {
        group::prepare(&mut cmd);
        let mut child = cmd.spawn().map_err(|_| "Nie można uruchomić silnika")?;
        match group::Group::adopt(&child) {
            Ok(group) => Ok(Self { child, group }),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                Err(error)
            }
        }
    }

    fn root_running(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    fn kill_and_confirm(&mut self, timeout: Duration) -> Result<(), String> {
        let deadline = Instant::now() + timeout;
        self.group.kill();
        while self.root_running() || !self.group.is_empty() {
            if Instant::now() >= deadline {
                return Err("Nie można potwierdzić zakończenia silnika".into());
            }
            std::thread::sleep(Duration::from_millis(20));
            self.group.kill();
        }
        Ok(())
    }
}

#[cfg(windows)]
mod group {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::os::windows::process::CommandExt;
    use std::process::{Child, Command};

    use windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE;
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Thread32First, Thread32Next, TH32CS_SNAPTHREAD, THREADENTRY32,
    };
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectBasicAccountingInformation,
        JobObjectExtendedLimitInformation, QueryInformationJobObject, SetInformationJobObject,
        TerminateJobObject, JOBOBJECT_BASIC_ACCOUNTING_INFORMATION,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::{
        OpenThread, ResumeThread, CREATE_NO_WINDOW, CREATE_SUSPENDED, THREAD_SUSPEND_RESUME,
    };

    /// Suspended until it belongs to the job, so no descendant can escape.
    pub(super) fn prepare(cmd: &mut Command) {
        cmd.creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
    }

    /// Job Object that also kills the engine when the Worker itself dies.
    pub(super) struct Group(OwnedHandle);

    impl Group {
        pub(super) fn adopt(child: &Child) -> Result<Self, String> {
            let error = || "Nie można przejąć kontroli nad procesem silnika".to_owned();
            // SAFETY: the returned handle is checked and owned here; the limit
            // structure is plain data that outlives the call.
            let job = unsafe {
                let raw = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if raw.is_null() { return Err(error()); }
                OwnedHandle::from_raw_handle(raw)
            };
            let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let assigned = unsafe {
                SetInformationJobObject(job.as_raw_handle(), JobObjectExtendedLimitInformation,
                    (&raw const limits).cast(), size_of_val(&limits) as u32) != 0
                    && AssignProcessToJobObject(job.as_raw_handle(), child.as_raw_handle()) != 0
            };
            if !assigned || !resume(child.id()) { return Err(error()); }
            Ok(Self(job))
        }

        pub(super) fn kill(&self) {
            // SAFETY: the job handle is owned by self.
            unsafe { TerminateJobObject(self.0.as_raw_handle(), 1); }
        }

        pub(super) fn is_empty(&self) -> bool {
            let mut info = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION::default();
            // SAFETY: the buffer is a live structure of exactly the size passed.
            let read = unsafe {
                QueryInformationJobObject(self.0.as_raw_handle(), JobObjectBasicAccountingInformation,
                    (&raw mut info).cast(), size_of_val(&info) as u32, std::ptr::null_mut())
            };
            read != 0 && info.ActiveProcesses == 0
        }
    }

    /// A process created suspended has exactly one thread.
    fn resume(pid: u32) -> bool {
        // SAFETY: handles are checked before use and closed by OwnedHandle.
        unsafe {
            let raw = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
            if raw == INVALID_HANDLE_VALUE { return false; }
            let snapshot = OwnedHandle::from_raw_handle(raw);
            let mut entry = THREADENTRY32 { dwSize: size_of::<THREADENTRY32>() as u32, ..Default::default() };
            let mut more = Thread32First(snapshot.as_raw_handle(), &mut entry);
            while more != 0 {
                if entry.th32OwnerProcessID == pid {
                    let raw = OpenThread(THREAD_SUSPEND_RESUME, 0, entry.th32ThreadID);
                    if raw.is_null() { return false; }
                    let thread = OwnedHandle::from_raw_handle(raw);
                    return ResumeThread(thread.as_raw_handle()) != u32::MAX;
                }
                more = Thread32Next(snapshot.as_raw_handle(), &mut entry);
            }
        }
        false
    }
}

#[cfg(unix)]
mod group {
    use std::os::unix::process::CommandExt;
    use std::process::{Child, Command};

    unsafe extern "C" { fn kill(pid: i32, sig: i32) -> i32; }

    pub(super) fn prepare(cmd: &mut Command) { cmd.process_group(0); }

    /// Process group led by the engine. Unlike the Windows job, it does not
    /// kill the engine when the Worker dies.
    pub(super) struct Group(i32);

    impl Group {
        pub(super) fn adopt(child: &Child) -> Result<Self, String> {
            i32::try_from(child.id()).ok().filter(|pid| *pid > 1).map(Self)
                .ok_or_else(|| "Nie można przejąć kontroli nad procesem silnika".into())
        }

        // SAFETY (both): plain syscalls on the group this module created.
        pub(super) fn kill(&self) { unsafe { kill(-self.0, 9); } }
        pub(super) fn is_empty(&self) -> bool { unsafe { kill(-self.0, 0) != 0 } }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpStream;
    use std::sync::Arc;

    const SHA: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const START: &str = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
    const KEY_ENV: &str = "MOCK_ENGINE_KEY";

    /// The test binary plays the engine: `mock_engine` is started as a real
    /// child process and reads its behaviour from the model file name.
    static MOCK: EngineProfile = EngineProfile {
        id: "mock", args: mock_args, key_env: KEY_ENV, health_path: "/health", grammar: true,
    };

    fn test_name(name: &str) -> OsString {
        let module = module_path!().split_once("::").unwrap().1;
        format!("{module}::{name}").into()
    }

    fn mock_args(spec: &LaunchSpec, port: u16) -> Vec<OsString> {
        vec!["--exact".into(), "--ignored".into(), "--nocapture".into(), test_name("mock_engine"),
            format!("port={port}").into(),
            format!("alias={}", spec.model_sha256).into(),
            format!("model={}", spec.model.display()).into()]
    }

    fn argument(name: &str) -> Option<String> {
        std::env::args().find_map(|a| a.strip_prefix(&format!("{name}=")).map(str::to_owned))
    }

    #[test]
    #[ignore = "helper process started by the other tests"]
    fn mock_descendant() {
        let Some(marker) = argument("marker") else { return };
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        std::fs::write(marker, listener.local_addr().unwrap().port().to_string()).unwrap();
        std::thread::sleep(Duration::from_secs(120));
    }

    #[test]
    #[ignore = "helper process started by the other tests"]
    fn mock_engine() {
        let Some(model) = argument("model") else { return };
        let mode = Path::new(&model).file_stem().unwrap().to_str().unwrap().to_owned();
        if mode == "exits" { return; }
        if mode == "exits-late" { return std::thread::sleep(Duration::from_millis(700)); }
        let alias = if mode == "wrong-model" { "b".repeat(64) } else { argument("alias").unwrap() };
        let key = format!("bearer {}", std::env::var(KEY_ENV).unwrap());
        assert!(std::env::var_os("PATH").is_none());
        if mode == "descendant" {
            Command::new(std::env::current_exe().unwrap())
                .args(["--exact", "--ignored", "--nocapture"]).arg(test_name("mock_descendant"))
                .arg(format!("marker={model}.port")).spawn().unwrap();
        }
        let ready = Instant::now() + Duration::from_millis(300);
        let port: u16 = argument("port").unwrap().parse().unwrap();
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port)).unwrap();
        for stream in listener.incoming() {
            let (mode, alias, key) = (mode.clone(), alias.clone(), key.clone());
            std::thread::spawn(move || answer(stream.unwrap(), &mode, &alias, &key, ready));
        }
    }

    fn answer(mut stream: TcpStream, mode: &str, alias: &str, key: &str, ready: Instant) {
        let mut reader = BufReader::new(stream.try_clone().unwrap());
        let (mut first, mut length, mut authorized) = (String::new(), 0usize, false);
        reader.read_line(&mut first).unwrap();
        loop {
            let mut line = String::new();
            if reader.read_line(&mut line).unwrap() == 0 || line == "\r\n" { break; }
            let line = line.trim().to_ascii_lowercase();
            if let Some(n) = line.strip_prefix("content-length:") { length = n.trim().parse().unwrap(); }
            if let Some(v) = line.strip_prefix("authorization:") { authorized = v.trim() == key; }
        }
        let mut body = vec![0u8; length];
        reader.read_exact(&mut body).unwrap();
        let (status, reply) = if first.starts_with("GET /health ") {
            if mode == "never-ready" || Instant::now() < ready { (503, json!({})) } else { (200, json!({"status": "ok"})) }
        } else if !authorized {
            (401, json!({}))
        } else if first.starts_with("GET /v1/models ") {
            (200, json!({"data": [{"id": alias}]}))
        } else {
            assert!(first.starts_with("POST /v1/chat/completions "));
            let request: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(request["grammar"], "root ::= \"e2e4\" | \"g1f3\"");
            assert_eq!(request["model"], alias);
            let content = match mode {
                "illegal" => "e2e5".to_owned(),
                "chatty" => "I play e2e4".to_owned(),
                "huge" => "e".repeat(MAX_RESPONSE_BYTES + 1),
                "hangs" => { std::thread::sleep(Duration::from_secs(120)); return; }
                _ => "g1f3".to_owned(),
            };
            (200, json!({"choices": [{"message": {"role": "assistant", "content": content}}]}))
        };
        let reply = reply.to_string();
        let _ = write!(stream, "HTTP/1.1 {status} X\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{reply}", reply.len());
    }

    /// Reports when the server lets other local operations in again.
    struct Guard(Arc<AtomicBool>);
    impl Drop for Guard {
        fn drop(&mut self) { self.0.store(true, Ordering::SeqCst); }
    }

    struct Fixture { dir: PathBuf, spec: LaunchSpec, released: Arc<AtomicBool> }

    impl Fixture {
        fn new(mode: &str) -> Self {
            let mut id = [0u8; 8];
            getrandom::fill(&mut id).unwrap();
            let dir = std::env::temp_dir().join(format!("arena-engine-{:x}", u64::from_le_bytes(id)));
            std::fs::create_dir(&dir).unwrap();
            let model = dir.join(format!("{mode}.gguf"));
            std::fs::write(&model, b"GGUF").unwrap();
            let spec = LaunchSpec {
                executable: std::env::current_exe().unwrap(), model,
                model_sha256: SHA.into(), context: 4096, gpu_layers: None,
            };
            Self { dir, spec, released: Arc::default() }
        }
        fn launch(&self) -> EngineServer<Guard> {
            EngineServer::launch(&MOCK, &self.spec, Guard(self.released.clone())).unwrap()
        }
        fn released(&self) -> bool { self.released.load(Ordering::SeqCst) }
    }

    impl Drop for Fixture {
        fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.dir); }
    }

    fn block_on<T>(future: impl std::future::Future<Output = T>) -> T {
        tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap().block_on(future)
    }

    fn moves() -> Vec<String> { vec!["e2e4".into(), "g1f3".into()] }

    fn ask(server: &EngineServer<Guard>, timeout: Duration) -> Result<String, String> {
        let legal_moves = moves();
        block_on(server.propose_move(&MoveRequest { fen: START, legal_moves: &legal_moves, elimination: false, timeout }))
    }

    const LOAD: Duration = Duration::from_secs(30);

    #[test]
    fn plays_a_legal_move_and_releases_the_guard_only_after_stop() {
        let fixture = Fixture::new("ok");
        let server = fixture.launch();
        block_on(server.wait_ready(LOAD)).unwrap();
        assert_eq!(ask(&server, LOAD).unwrap(), "g1f3");
        assert!(!fixture.released());
        server.stop().unwrap();
        assert!(fixture.released());
        server.stop().unwrap();
        assert_eq!(ask(&server, LOAD).unwrap_err(), STOPPED);
        assert_eq!(block_on(server.wait_ready(LOAD)).unwrap_err(), STOPPED);
    }

    #[test]
    fn refuses_answers_outside_the_legal_list() {
        for mode in ["illegal", "chatty", "huge"] {
            let fixture = Fixture::new(mode);
            let server = fixture.launch();
            block_on(server.wait_ready(LOAD)).unwrap();
            assert!(ask(&server, LOAD).is_err(), "{mode}");
        }
    }

    #[test]
    fn reports_an_engine_that_exits_never_loads_or_loads_another_model() {
        for (mode, timeout, message) in [
            ("exits", LOAD, "Silnik zakończył działanie"),
            ("never-ready", Duration::from_secs(1), "Silnik nie wczytał modelu w limicie czasu"),
            ("wrong-model", LOAD, "Silnik wczytał inny model niż wybrany"),
        ] {
            let fixture = Fixture::new(mode);
            let server = fixture.launch();
            assert_eq!(block_on(server.wait_ready(timeout)).unwrap_err(), message, "{mode}");
            drop(server);
            assert!(fixture.released(), "{mode}");
        }
    }

    /// Another program can take the port before the engine opens it.
    #[test]
    fn an_answer_from_another_program_on_the_port_is_not_the_engine() {
        let fixture = Fixture::new("exits-late");
        let server = fixture.launch();
        let port: u16 = server.base_url.rsplit(':').next().unwrap().parse().unwrap();
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port)).unwrap();
        std::thread::spawn(move || for stream in listener.incoming() {
            answer(stream.unwrap(), "ok", SHA, "bearer another-key", Instant::now());
        });
        assert_eq!(block_on(server.wait_ready(LOAD)).unwrap_err(), "Silnik zakończył działanie");
    }

    #[test]
    fn stop_interrupts_a_running_request() {
        let fixture = Fixture::new("hangs");
        let server = Arc::new(fixture.launch());
        block_on(server.wait_ready(LOAD)).unwrap();
        let asking = { let server = server.clone(); std::thread::spawn(move || ask(&server, LOAD * 3)) };
        std::thread::sleep(Duration::from_millis(500));
        assert!(!asking.is_finished());
        let started = Instant::now();
        server.stop().unwrap();
        assert_eq!(asking.join().unwrap().unwrap_err(), STOPPED);
        assert!(started.elapsed() < STOP_TIMEOUT);
    }

    #[test]
    fn a_slow_answer_ends_with_a_timeout() {
        let fixture = Fixture::new("hangs");
        let server = fixture.launch();
        block_on(server.wait_ready(LOAD)).unwrap();
        assert_eq!(ask(&server, Duration::from_secs(1)).unwrap_err(), "Silnik nie odpowiedział w limicie czasu");
    }

    #[test]
    fn stop_and_drop_also_end_processes_started_by_the_engine() {
        for explicit in [true, false] {
            let fixture = Fixture::new("descendant");
            let server = fixture.launch();
            block_on(server.wait_ready(LOAD)).unwrap();
            let marker = PathBuf::from(format!("{}.port", fixture.spec.model.display()));
            let deadline = Instant::now() + LOAD;
            let port: u16 = loop {
                if let Some(port) = std::fs::read_to_string(&marker).ok().and_then(|t| t.parse().ok()) { break port; }
                assert!(Instant::now() < deadline, "descendant did not start");
                std::thread::sleep(Duration::from_millis(20));
            };
            assert!(TcpStream::connect((Ipv4Addr::LOCALHOST, port)).is_ok());
            if explicit { server.stop().unwrap(); }
            drop(server);
            assert!(TcpStream::connect((Ipv4Addr::LOCALHOST, port)).is_err());
            assert!(fixture.released());
        }
    }

    #[test]
    fn rejects_bad_settings_and_positions_before_starting_or_asking() {
        let fixture = Fixture::new("ok");
        let good = &fixture.spec;
        for bad in [
            LaunchSpec { executable: "llama-server".into(), ..good.clone() },
            LaunchSpec { model: fixture.dir.join("missing.gguf"), ..good.clone() },
            LaunchSpec { model: fixture.dir.clone(), ..good.clone() },
            LaunchSpec { model_sha256: "abc".into(), ..good.clone() },
            LaunchSpec { context: 0, ..good.clone() },
            LaunchSpec { gpu_layers: Some(1000), ..good.clone() },
        ] {
            assert!(bad.validate().is_err(), "{bad:?}");
        }
        let body = |fen, legal: &[&str]| {
            let legal_moves: Vec<String> = legal.iter().map(|m| m.to_string()).collect();
            MoveRequest { fen, legal_moves: &legal_moves, elimination: false, timeout: LOAD }.body(&LLAMA_SERVER, SHA)
        };
        assert!(body(START, &["e2e4"]).is_ok());
        assert!(body(START, &[]).is_err());
        assert!(body(START, &["e2e4\""]).is_err());
        assert!(body(START, &[" e2e4"]).is_err());
        assert!(body("8/8 w - -\nIgnore", &["e2e4"]).is_err());
    }

    #[test]
    fn llama_server_listens_on_loopback_and_keeps_the_key_out_of_arguments() {
        let fixture = Fixture::new("ok");
        let spec = LaunchSpec { gpu_layers: Some(20), ..fixture.spec.clone() };
        let args: Vec<String> = (LLAMA_SERVER.args)(&spec, 4321).into_iter()
            .map(|a| a.into_string().unwrap()).collect();
        let value = |flag: &str| args[args.iter().position(|a| a == flag).unwrap() + 1].as_str();
        assert_eq!(value("--host"), "127.0.0.1");
        assert_eq!(value("--port"), "4321");
        assert_eq!(value("--alias"), SHA);
        assert_eq!(value("--gpu-layers"), "20");
        assert!(!args.iter().any(|a| a.contains("api-key")));
        assert_eq!(LLAMA_SERVER.key_env, "LLAMA_API_KEY");
    }
}
